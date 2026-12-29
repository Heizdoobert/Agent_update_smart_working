# Project Rules: agent-system

Cognitive engine for AI agents.

## 1. Environment & Stack
- **Python:** ≥3.14 hard floor (`test_python_floor.py` guards it).
- **Runtime deps:** ZERO. `fastembed` is optional (`[embed]`) — BM25-only must always work.
- **Test:** pytest · **Lint:** ruff (project config, py314 target) · **Types:** mypy (strict)

## 2. Standard Commands
```bash
# gates — run in THIS order, same as CI
python scripts/check_static.py   # ruff + mypy, also covers deploy/
pytest -q
python -B -m pytest -q deploy/trust_boundary/tests   # Linux only
agent-system doctor --json
```

## 3. Standing Rules
- **CI truth is `.github/workflows/ci.yml`** (ruff → mypy → test, 3-OS matrix, py3.14). Reproduce its exact scope; do not hand-append `--select` (bypasses per-file-ignores).
- **mypy gate must stay green.** 2026-12-04: `memory/semantic.py` hybrid-RRF loop shadowed `item_id` (MemoryItem then str) → 4 errors; fixed by renaming the final loop var `rid`. Pattern: never reuse a loop var for a different type in the same scope.
- **RAG first.** Before task work: `agent-system memory search --query "<domain>" --top-k 3`. After durable learnings: `agent-system memory index --id agent-system-<topic> --content "<≤1600ch>" --category <cat>`.
- **ContextBudget is the single byte source** (`core/truncator.py`): SCRATCHPAD 16KB · PARENT 32KB · MCP_DEFAULT 16KB · MCP_EXPANDED 48KB · TOTAL 96KB. Every egress truncates under its cap and stays valid JSON.
- **`AGENT_SYSTEM_DB_DIR`** pins the durable store (`~/.agent_system/agent_system.db` by default). `init --auto`/`scan` write a *project-local* store at `.agent/memory.db` — different path, do not conflate.
- **Isolated CLI runs:** `export AGENT_SYSTEM_DB_DIR=<tmp>` so `SQLiteStore(store=None)` lands in a throwaway DB.
- **No secrets in output, no Drive deletion, no fabricated results** — canonical Pixi rules apply.
- **Branch from origin/main** (never a stale local main). **Final decision is always the user.** Commit/push only on explicit "duyệt"/"approve".

## 4. Known State (2026-12-11, "khóa sổ")
- mypy 0/67 files (strict) · ruff clean · 651 passed, 1 skipped (full `pytest` run, 2026-12-11, branch `refactor/audit-structure-types`).
- `docs/MIGRATION-LOG.md` is the **canonical cross-repo ledger** (Supabase/Light-Story house rules) — intentional, do NOT "clean" it. Its bullets will reappear in any regenerated `.agent/rules.md`; if that happens, rewrite this file by hand.
