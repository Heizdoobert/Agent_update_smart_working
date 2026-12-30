"""`agent-system doctor`: one-screen health report.

Most checks are read-only and offline; the memory/priors checks initialize the
local store's schema idempotently (`CREATE ... IF NOT EXISTS`) and then read it,
so a brand-new or already-populated DB both pass the gate.
"""

from __future__ import annotations

import importlib.util
import json
import os
import sqlite3
import sys
from pathlib import Path
from typing import TypedDict

from agent_system import __version__, flow
from agent_system.sdk import installer
from agent_system.storage.sqlite_store import SQLiteStore

# The three core schema-v2 tables every healthy store must expose, and the
# columns that make `semantic_memories` schema-v2 (embedding + parent-child
# links + reinforcement). Checked against a freshly-initialized store so the
# gate works on a brand-new DB, not just a legacy one.
_CORE_TABLES = ("semantic_memories", "recovery_recipes", "sessions")
_SEMANTIC_V2_COLUMNS = ("embedding", "source_task_id", "source_issue_key", "reinforcement_count")


def _registered(path: Path) -> bool:
    try:
        return "agent-system" in json.loads(path.read_text(encoding="utf-8")).get("mcpServers", {})
    except Exception:
        return False


class DoctorCheck(TypedDict):
    name: str
    ok: bool
    detail: str
    required: bool


class DoctorReport(TypedDict):
    ok: bool
    checks: list[DoctorCheck]


def _priors_smoke_detail(store: SQLiteStore) -> str:
    """Run one 0-LLM prior-estimation pass over the store and report the outcome.

    Raises on any exception so the caller can record a failing check; returns a
    human-readable detail string on success.
    """
    # Deferred imports keep `doctor` cheap to import and avoid any import-order
    # coupling with the memory/reasoning packages.
    from agent_system.memory.episodic import EpisodicMemory
    from agent_system.memory.semantic import SemanticMemory
    from agent_system.reasoning.priors import MemoryPriorEstimator
    from agent_system.reasoning.transition import ActionDefinition

    estimator = MemoryPriorEstimator(
        semantic_memory=SemanticMemory(store=store),
        episodic_memory=EpisodicMemory(store=store),
    )
    result = estimator.estimate(
        [ActionDefinition(name="doctor_smoke", cost=1.0, preconditions={}, effects={"done": True})],
        goal_context="",
    )
    if result.cost_multipliers or result.action_bonuses:
        return "MemoryPriorEstimator.estimate() ran clean (non-neutral prior observed)"
    return "MemoryPriorEstimator.estimate() ran clean (neutral prior on empty store)"


def run() -> DoctorReport:
    checks: list[DoctorCheck] = []

    def add(name: str, ok: bool, detail: str, required: bool = True) -> None:
        checks.append({"name": name, "ok": ok, "detail": detail, "required": required})

    add("python", sys.version_info >= (3, 14), f"{sys.version.split()[0]} (requires >=3.14)")
    add("version", True, __version__)

    # Memory store: initialize the schema on a fresh DB (safe: CREATE ... IF NOT
    # EXISTS), then verify the three core schema-v2 tables and the semantic
    # column set. We deliberately stop relying on the legacy `memories` table so
    # a brand-new store (or one post-migration) does not fail the gate.
    store: SQLiteStore | None = None
    try:
        from agent_system.memory.episodic import EpisodicMemory
        from agent_system.memory.semantic import resolve_db_path

        store = SQLiteStore(resolve_db_path(Path.cwd()))
        EpisodicMemory(store)  # ensures `recovery_recipes` exists (schema-v2)
        
        db_ok = False
        db_detail = ""
        cols = set()
        try:
            c = sqlite3.connect(str(store.db_path))
            try:
                c.row_factory = sqlite3.Row
                if c.execute("PRAGMA quick_check").fetchone()[0].lower() != "ok":
                    db_detail = "DB integrity check failed (PRAGMA quick_check)"
                else:
                    counts = {t: c.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in _CORE_TABLES}
                    scoped = c.execute("SELECT COUNT(*) FROM checkout_recipes").fetchone()[0]
                    counts["recovery_recipes"] += scoped
                    cols = {r["name"] for r in c.execute("PRAGMA table_info(semantic_memories);").fetchall()}
                    db_ok = True
                    db_detail = f"{store.db_path} (semantic_memories={counts['semantic_memories']}, recovery_recipes={counts['recovery_recipes']}, sessions={counts['sessions']})"
            finally:
                c.close()
        except Exception as e:
            db_detail = f"Connection failed: {str(e)}"
        
        add("memory-db", db_ok, db_detail)
        missing = sorted(set(_SEMANTIC_V2_COLUMNS) - cols)
        if missing:
            add("schema-v2", False, f"semantic_memories missing schema-v2 columns: {', '.join(missing)}")
        else:
            add("schema-v2", True, "semantic_memories schema-v2 OK (embedding, source_task_id, source_issue_key, reinforcement_count)")
    except Exception as e:
        add("memory-db", False, str(e)[:200])
        add("schema-v2", False, f"could not initialize/inspect schema: {str(e)[:120]}")

    has_embed = importlib.util.find_spec("fastembed") is not None and os.environ.get("AGENT_SYSTEM_NO_EMBED") != "1"
    add("embeddings", has_embed, "fastembed" if has_embed else "BM25 only (pip install 'agent-system[embed]')", required=False)

    clients = {
        "claude-desktop": installer.get_claude_desktop_config_path(),
        "cursor": installer.get_cursor_config_path(),
        "antigravity": installer.get_antigravity_config_path(),
        "windsurf": installer.get_windsurf_config_path(),
    }
    reg = [n for n, p in clients.items() if p and _registered(p)]
    add("mcp-clients", bool(reg), ", ".join(reg) or "none registered (agent-system install)", required=False)
    add("llm-patcher", True, "on" if os.environ.get("AGENT_SYSTEM_LLM_PATCH") == "1" else "off (AGENT_SYSTEM_LLM_PATCH=1 to enable)", required=False)

    # priors-smoke (0-LLM, read-only): the memory-guided prior path must not raise.
    try:
        if store is None:
            from agent_system.memory.episodic import EpisodicMemory
            from agent_system.memory.semantic import resolve_db_path

            store = SQLiteStore(resolve_db_path(Path.cwd()))
            EpisodicMemory(store)
        add("priors-smoke", True, _priors_smoke_detail(store))
    except Exception as e:
        add("priors-smoke", False, f"priors path raised: {str(e)[:160]}")

    exe = flow.find()
    add("flow-task", bool(exe), exe or "not found: agent -> task engine bridge disabled", required=False)

    return {"ok": all(c["ok"] for c in checks if c["required"]), "checks": checks}


def render(report: DoctorReport) -> str:
    lines = [f"{'OK ' if c['ok'] else ('FAIL' if c['required'] else 'warn')}  {c['name']:<12} {c['detail']}" for c in report["checks"]]
    return "\n".join(lines) + "\n"
