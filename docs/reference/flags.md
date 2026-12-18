# Feature flag ledger

Every feature flag is an environment variable read by its caller on each call (never cached at import). Each flag needs one row below. `tests/test_flag_ledger.py` fails when a flag token in `agent_system/**/*.py` has no row, when a row lacks an owner, default or ISO expiry, or when the expiry date has passed.

Renewal: change the expiry in the row with a one-line reason in the row. Config keys (`AGENT_SYSTEM_NO_EMBED`, `AGENT_SYSTEM_DB_DIR`, `AGENT_SYSTEM_CLAUDE`, `AGENT_SYSTEM_NO_WIZARD`) are not feature flags; they are listed by name in the test and need no row.

| Flag | Default | Owner | Expiry | Removal action |
|---|---|---|---|---|
| `AGENT_SYSTEM_EVENTS` | off (only `1` enables) | repo maintainer | 2027-06-30 | Unset the variable. Remove `agent_system/core/events.py` and its call sites with `git revert` of the runtime-truth slices. Writes JSON event lines to stderr only. |
| `AGENT_SYSTEM_LLM_PATCH` | off (only `1` enables) | repo maintainer | 2027-06-30 | Existing gate in `agent_system/reflection/llm_patcher.py`. Costs tokens, so it is never implicit. Remove the gate and its doctor line when the LLM patcher is retired. |
