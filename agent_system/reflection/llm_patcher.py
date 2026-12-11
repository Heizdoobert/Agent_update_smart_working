"""Opt-in LLM patcher for SelfReflector: asks a cheap Claude model to fix diagnostics the rule patcher cannot.

Security posture (see docs/reports/REFACTOR_AUDIT_2026-12-11.md):
- The model's output is untrusted. A candidate is accepted only if it adds no
  import and no call absent from the original, keeps every top-level def/class,
  and is not drastically shorter. Anything else falls back to the original artifact.
- The child process runs in an empty scratch directory, so project-local Claude
  settings in the caller's working directory are not picked up.
- The child environment is an allowlist; secrets in the parent environment are not forwarded.
- The binary is AGENT_SYSTEM_CLAUDE if set, else the `claude` found on PATH. No hidden host paths.
"""

from __future__ import annotations

import ast
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Callable
from dataclasses import dataclass, field

from agent_system.core.contracts import DiagnosticItem

Patcher = Callable[[str, list[DiagnosticItem]], str]
RULE_FIXABLE = {"FORBIDDEN_IMPORT", "FORBIDDEN_CALL", "MISSING_RETURN_TYPE", "BARE_EXCEPT"}  # fixed by SelfReflector rules

# Environment allowlist for the child: exact names plus prefixes. Everything else
# (API keys, tokens, AGENT_SYSTEM_* switches) is withheld from the model process.
_ENV_NAMES = frozenset({"PATH", "HOME", "USER", "LANG", "LC_ALL", "TMPDIR"})
_ENV_PREFIXES = ("ANTHROPIC_", "CLAUDE_", "XDG_")
_MIN_LENGTH_RATIO = 0.5


@dataclass
class _Facts:
    imports: set[str] = field(default_factory=set)
    calls: set[str] = field(default_factory=set)
    top_level: set[str] = field(default_factory=set)


def _dotted(node: ast.expr) -> str | None:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        base = _dotted(node.value)
        return f"{base}.{node.attr}" if base else None
    return None


def _facts(source: str) -> _Facts | None:
    """Collect imports, call names and top-level definitions; None if the source does not parse."""
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError):
        return None
    facts = _Facts()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            facts.imports.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            module = "." * node.level + (node.module or "")
            facts.imports.add(module)
            facts.imports.update(f"{module}.{alias.name}" for alias in node.names)
        elif isinstance(node, ast.Call):
            name = _dotted(node.func)
            if name:
                facts.calls.add(name)
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            facts.top_level.add(node.name)
    return facts


def _note(message: str) -> None:
    sys.stderr.write(f"[llm-patcher] {message}\n")


def _accept(original: str, candidate: str) -> bool:
    """True only when the candidate adds no capability and keeps the artifact's structure."""
    before = _facts(original)
    after = _facts(candidate)
    if before is None:
        _note("original does not parse; LLM candidate not validated, keeping original")
        return False
    if after is None:
        _note("candidate does not parse; keeping original")
        return False
    added = (after.imports - before.imports) | (after.calls - before.calls)
    if added:
        _note(f"candidate adds capabilities {sorted(added)}; keeping original")
        return False
    dropped = before.top_level - after.top_level
    if dropped:
        _note(f"candidate drops top-level definitions {sorted(dropped)}; keeping original")
        return False
    if len(candidate) < _MIN_LENGTH_RATIO * len(original):
        _note("candidate is drastically shorter than the original; keeping original")
        return False
    return True


def _resolve_binary() -> str | None:
    return os.environ.get("AGENT_SYSTEM_CLAUDE") or shutil.which("claude")


def _child_env() -> dict[str, str]:
    return {
        k: v
        for k, v in os.environ.items()
        if k in _ENV_NAMES or k.startswith(_ENV_PREFIXES)
    }


def claude_patcher(model: str = "haiku", max_usd: float = 0.20, timeout: int = 120) -> Patcher:
    """Return a patcher that calls `claude -p` (no tools, no session, empty scratch cwd).

    Spend cap: one model call per patcher instance. Callers create a fresh patcher
    per reflect run (see default_patcher), so this is one call per run.
    """
    calls = 0

    def patch(artifact: str, diagnostics: list[DiagnosticItem]) -> str:
        nonlocal calls
        diagnostics = [d for d in diagnostics if d.code not in RULE_FIXABLE]
        if not diagnostics:  # the reflector's rule patcher handles these for free
            return artifact
        if calls >= 1:
            return artifact
        calls += 1
        exe = _resolve_binary()
        if exe is None:
            _note("no claude binary found (set AGENT_SYSTEM_CLAUDE or install claude); keeping original")
            return artifact
        issues = "\n".join(f"- line {d.line}: {d.code} {d.message}" for d in diagnostics)
        prompt = (
            "Fix the violations in this code. Reply with ONLY the complete corrected code, "
            f"no explanation, no markdown fences.\n\nViolations:\n{issues}\n\nCode:\n{artifact}"
        )
        with tempfile.TemporaryDirectory(prefix="llm-patch-") as scratch:
            try:
                proc = subprocess.run(
                    [exe, "-p", "--model", model, "--output-format", "json", "--no-session-persistence",
                     "--max-budget-usd", str(max_usd), "--setting-sources", "project", "--strict-mcp-config",
                     "--disable-slash-commands", "--tools", ""],
                    input=prompt, capture_output=True, text=True, timeout=timeout,
                    cwd=scratch, env=_child_env(),
                )
            except (OSError, subprocess.TimeoutExpired) as exc:
                _note(f"claude invocation failed: {exc}; keeping original")
                return artifact
        if proc.returncode != 0:
            return artifact
        try:
            payload = json.loads(proc.stdout)
        except json.JSONDecodeError:
            _note("claude output is not JSON; keeping original")
            return artifact
        if not isinstance(payload, dict) or payload.get("is_error") or not isinstance(payload.get("result"), str):
            _note("claude reported an error or unexpected payload; keeping original")
            return artifact
        text = payload["result"].strip()
        fenced = re.match(r"^```[\w-]*\n(.*?)\n```$", text, re.DOTALL)
        candidate = fenced.group(1) if fenced else text or artifact
        if candidate == artifact or not _accept(artifact, candidate):
            return artifact
        return candidate

    return patch


def default_patcher() -> Patcher | None:
    """LLM patcher only when AGENT_SYSTEM_LLM_PATCH=1 (costs tokens, so never implicit)."""
    return claude_patcher() if os.environ.get("AGENT_SYSTEM_LLM_PATCH") == "1" else None
