# ADR 0004 — Version the SQLite schema with `PRAGMA user_version`

- Status: Accepted, 2026-12-15
- Source: A-5.2, A-5.1

## Context

agent-system creates its tables with `CREATE TABLE IF NOT EXISTS` (`agent_system/storage/sqlite_store.py:102-180`, `agent_system/memory/episodic.py:25`). The only migration is a guarded `ALTER TABLE semantic_memories ADD COLUMN` loop (`agent_system/storage/sqlite_store.py:166-174`). There is no schema version, so the code cannot tell which migrations a database file has already had.

## Decision

- Store the schema version in `PRAGMA user_version`.
- Migrations are numbered and forward-only; on open, apply every migration above the stored version inside a transaction, then set the new version.
- The global DB (`~/.agent_system/agent_system.db`, or `AGENT_SYSTEM_DB_DIR`) holds memory, recipes and sessions. `.agent/memory.db` is a per-project scan index that can be rebuilt (A-5.1).

## Consequences

- The existing `ALTER` loop becomes migration 1 (or the baseline) so current databases upgrade cleanly `[ASSUMPTION: baseline numbering chosen at implementation]`.
- No down-migrations; restore from a file copy if needed.
- The `doctor` "schema-v2" check (`agent_system/doctor.py:103-107`, run in CI by the doctor gate) should read `user_version`.
- Details per table: [DATABASE_DESIGN.md](../DATABASE_DESIGN.md).
