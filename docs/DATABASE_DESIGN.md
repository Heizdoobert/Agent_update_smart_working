# Database Design — agent-system + FLOW_SKILL

Status: Draft for HARD GATE 2. Branch `docs/srs-architecture` (base `origin/main` 806268c).
Related: [SRS.md](SRS.md), [ARCHITECTURE.md](ARCHITECTURE.md), [API_SPEC.md](API_SPEC.md), [STATE_MACHINES.md](STATE_MACHINES.md).

Conventions:
- **As-Is** = implemented today, cited as `agent_system/<path>:<line>` (this tree) or `FLOW_SKILL/flow_engine/<path>:<line>`.
- **To-Be** = decided in discovery, cited by answer ID (`A-x.y`). Nothing To-Be exists in code yet.
- FLOW_SKILL citations are from branch `feature/orchestrator-route` at `b582a35`. That branch splits `plan.py` into the `plan/` package; FLOW_SKILL `main` (`faa9fc3`) does not have `plan/`. [VERIFY: line numbers against FLOW_SKILL main after that branch merges.]

---

## 1. Storage overview

| Store | Owner | Technology | Role | Authority |
|---|---|---|---|---|
| Global DB `~/.agent_system/agent_system.db` | agent-system | SQLite 3 (stdlib), WAL | memory, recipes, sessions, traces | As-Is default (`agent_system/storage/sqlite_store.py:20-24`); To-Be authoritative (A-5.1) |
| Project DB `<root>/.agent/memory.db` | agent-system | SQLite 3, same schema | docs indexed by `init --auto` / `agent_init_auto` | As-Is (`agent_system/sdk/ingestion.py:105-111`); To-Be rebuildable scan index only (A-5.1) |
| Plan store `FLOW_HOME/plans/<pid>/` | FLOW_SKILL | JSON / Markdown / JSONL files | plan truth | As-Is (`FLOW_SKILL/flow_engine/plan/lifecycle.py:231-235`); To-Be single source of truth (A-3.2b) |
| Redis | FLOW_SKILL | Redis hashes / strings | plan mirror, single-task records | As-Is required for single tasks (`FLOW_SKILL/flow_engine/engine.py:84`); To-Be optional (A-5.4) |
| Engine log `FLOW_HOME/logs/flow_engine.log` | FLOW_SKILL | JSON lines (append) | event log | As-Is (`FLOW_SKILL/flow_engine/engine.py:18`, `:70-73`) |

FLOW_SKILL never opens the SQLite files. It reaches memory only by running the `agent-system` CLI (`FLOW_SKILL/flow_engine/bridge_client.py`, wiring row R-07).

---

## 2. agent-system SQLite schema (As-Is)

### 2.1 ER diagram

There are no declared foreign keys. The links below are logical joins the code performs.

```mermaid
erDiagram
    sessions {
        TEXT session_id PK
        TEXT data_json "NOT NULL"
        REAL created_at "NOT NULL"
        REAL updated_at "NOT NULL"
    }
    traces {
        INTEGER trace_id PK "AUTOINCREMENT"
        TEXT task_id "NOT NULL"
        INTEGER step_index "NOT NULL"
        TEXT action "NOT NULL"
        TEXT observation "NOT NULL"
        REAL reward "DEFAULT 0.0"
        INTEGER done "DEFAULT 0"
        REAL timestamp "NOT NULL"
        TEXT metadata_json "DEFAULT '{}'"
    }
    memories {
        TEXT item_id PK
        TEXT category "NOT NULL"
        TEXT content "NOT NULL"
        REAL score "DEFAULT 1.0"
        REAL timestamp "NOT NULL"
        TEXT metadata_json "DEFAULT '{}'"
    }
    memory_vectors {
        TEXT item_id PK
        BLOB vec "NOT NULL"
    }
    semantic_memories {
        TEXT item_id PK
        TEXT content "NOT NULL"
        BLOB embedding
        TEXT source_task_id
        TEXT source_issue_key
        INTEGER reinforcement_count "DEFAULT 1"
        TEXT metadata_json
        REAL updated_at
    }
    semantic_fts {
        TEXT item_id "UNINDEXED"
        TEXT category
        TEXT content
    }
    checkout_documents {
        TEXT checkout PK
        TEXT rel_doc PK
        TEXT fingerprint "NOT NULL"
    }
    recovery_recipes {
        TEXT issue_key PK
        TEXT recipe "NOT NULL"
        TEXT tags_json "DEFAULT '[]'"
        INTEGER success_count "DEFAULT 1"
        REAL last_used "NOT NULL"
    }
    semantic_memories ||--o| memories : "same item_id"
    semantic_memories ||--o| semantic_fts : "same item_id"
    memories ||--o| memory_vectors : "same item_id"
    traces ||--o{ semantic_memories : "task_id = source_task_id"
    checkout_documents ||--o{ semantic_memories : "doc_parent:{prefix}{rel_doc} = source_task_id"
```

### 2.2 Connection and PRAGMAs (As-Is)

| Setting | Value | Source |
|---|---|---|
| `journal_mode` | WAL | `agent_system/storage/sqlite_store.py:40` |
| `synchronous` | NORMAL | `agent_system/storage/sqlite_store.py:41` |
| `busy_timeout` | 5000 ms | `agent_system/storage/sqlite_store.py:42` |
| `sqlite3.connect(timeout=)` | 10.0 s | `agent_system/storage/sqlite_store.py:33-37` |
| Lock retry | 5 attempts, backoff `0.05 * 2^n` s, only on `locked`/`busy` errors | `agent_system/storage/sqlite_store.py:69-93` |
| Write lock up front | `BEGIN IMMEDIATE` when `immediate=True` | `agent_system/storage/sqlite_store.py:45-67` |
| DB path | `AGENT_SYSTEM_DB_DIR` or `~/.agent_system`, file `agent_system.db` | `agent_system/storage/sqlite_store.py:20-24` |
| Foreign keys | not enabled, none declared | whole of `sqlite_store.py` |
| Schema version | none (`PRAGMA user_version` not used anywhere) | grep of `agent_system/` |

A new connection is opened for every transaction and closed afterwards (`agent_system/storage/sqlite_store.py:56-67`).

### 2.3 Table specifications

#### sessions
- Purpose: one key-value bag per session (for example `active_goal`), plus MCP token accounting under `data_json["token_accounting"]`.
- DDL: `agent_system/storage/sqlite_store.py:100-109`. No secondary index.
- Writers: `SessionManager.save_session` upsert (`agent_system/core/session.py:240-256`), `record_token_usage` (read-modify-write under one transaction, `agent_system/core/session.py:111-228`), `delete_session` (`:258-263`).
- Readers: `get_session` (`agent_system/core/session.py:87-103`), `list_sessions` ordered by `updated_at DESC` (`:265-268`), doctor counts (`agent_system/doctor.py:26`).
- Entry points: CLI `session list|get|set|delete` (`agent_system/cli/main.py:390-422`); MCP dispatcher records token usage when a call passes `session_id` (`agent_system/mcp/tools.py:361-375`).
- Constraints: `session_id` is a PK. When the caller gives no ID, `create_session` generates the first 8 characters of a uuid4 (`agent_system/core/session.py:76`). There is no TTL and no end state (see STATE_MACHINES.md §5).

#### traces
- Purpose: episodic step log; also stores the "parent" rows of brownfield documents.
- DDL: `agent_system/storage/sqlite_store.py:111-125`. Indexes `idx_traces_task(task_id)` (`:126`) and `idx_traces_task_step(task_id, step_index)` (`:164`). The second index makes the first redundant.
- Writers: `EpisodicMemory.record_trace` (`agent_system/memory/episodic.py:36-59`); ingestion writes one row per document with `action='ingest_doc'` and `task_id = doc_parent:<prefix><rel_doc>` (`agent_system/sdk/ingestion.py:334-338`); `_clear_document` deletes by `task_id` (`agent_system/sdk/ingestion.py:365`).
- Readers: `get_traces` (`agent_system/memory/episodic.py:61-86`), parent expansion during search (`agent_system/memory/semantic.py:635-655`), distiller (`agent_system/distillation/distiller.py:72`).

#### memories (legacy keyword table)
- Purpose: keyword and BM25 source, joined to `memory_vectors`. Its own comment calls it "the FTS/BM25 keyword source of truth" (`agent_system/storage/sqlite_store.py:143-146`).
- DDL: `agent_system/storage/sqlite_store.py:128-140`. Index `idx_memories_cat(category)`.
- Writers: `SemanticMemory.index_document` upsert (`agent_system/memory/semantic.py:417-429`); ingestion insert with `category='brownfield_doc'` (`agent_system/sdk/ingestion.py:348-350`).
- Readers: one-time copy into `semantic_memories` (`agent_system/memory/semantic.py:286-312`); vector search join (`agent_system/memory/semantic.py:709-715`).

#### memory_vectors
- Purpose: float32 embedding blob per item, "kept for backward compat with old readers" (`agent_system/memory/semantic.py:448`).
- DDL: `agent_system/storage/sqlite_store.py:142`.
- Writers: `agent_system/memory/semantic.py:448-454` (INSERT OR REPLACE, only when the embedder produced a vector); `agent_system/sdk/ingestion.py:354-355`.
- Readers: `_vector_search` (`agent_system/memory/semantic.py:701-757`).

#### semantic_memories (primary memory table)
- Purpose: persistent semantic memory, with lineage (`source_task_id`, `source_issue_key`) and reinforcement.
- DDL: `agent_system/storage/sqlite_store.py:147-160`. Indexes `idx_semantic_task_id` and `idx_semantic_issue_key` (`:161-162`).
- Migration: guarded `ALTER TABLE ... ADD COLUMN` for `source_task_id`, `source_issue_key` and `reinforcement_count` (`agent_system/storage/sqlite_store.py:166-174`). Rows are copied once from `memories` when `semantic_memories` holds fewer rows (`agent_system/memory/semantic.py:286-312`). `doctor` names this shape "schema-v2" (`agent_system/doctor.py:23-26`, `:94-107`).
- Writers: `index_document` (`agent_system/memory/semantic.py:348-454`): an insert, or on a dedupe hit `UPDATE ... reinforcement_count = reinforcement_count + 1` (`:389-401`). Ingestion inserts chunk rows with `item_id = doc:<prefix><rel>:<idx>` (`agent_system/sdk/ingestion.py:339-347`) and clears them by `source_task_id` (`:357-365`).
- Dedupe rule (As-Is): runs only when an embedding exists; cosine ≥ `DEDUP_THRESHOLD = 0.90` (`agent_system/memory/semantic.py:34`). A match is skipped when its `source_issue_key` differs or the two texts have opposite polarity (`agent_system/memory/semantic.py:456-500`). The scan reads every embedded row (O(n) per write). Without fastembed there is no dedupe.

#### semantic_fts (virtual, optional)
- DDL: `CREATE VIRTUAL TABLE ... USING fts5(item_id UNINDEXED, category, content, tokenize='porter unicode61')` (`agent_system/memory/semantic.py:267-284`). It is created only when the SQLite build has FTS5. Otherwise search falls back to the in-process `PurePythonBM25` (`agent_system/memory/semantic.py:259-263`, `:656-665`).
- Writers: delete then insert per item (`agent_system/memory/semantic.py:431-436`); `agent_system/sdk/ingestion.py:352-353`, `:362-363` (delete).

#### checkout_documents
- Purpose: incremental ingestion. The fingerprint (`sha256:size`) of each indexed document, per checkout.
- DDL: `agent_system/storage/sqlite_store.py:175-180`. Composite PK `(checkout, rel_doc)`.
- Writers and readers: `agent_system/sdk/ingestion.py:258-321`. Unchanged files are skipped unless `--force` is given. A vanished file deletes its row and chunks (`:309-312`). The write runs under `BEGIN IMMEDIATE` and re-checks the fingerprint (`:292-305`).

#### recovery_recipes
- Purpose: error signature → fix recipe, reinforced on every reuse.
- DDL: lazily created by `EpisodicMemory` (`agent_system/memory/episodic.py:21-34`), not by `SQLiteStore`.
- Writers: upsert that increments `success_count` (`agent_system/memory/episodic.py:88-109`). Called by CLI `memory recipe-record` (`agent_system/cli/main.py:329-333`), MCP `agent_memory_recipe_record` (`agent_system/mcp/tools.py:667`), and FLOW_SKILL through `bridge.record_recipe` (`FLOW_SKILL/flow_engine/plan/execute.py:182-184`, `FLOW_SKILL/flow_engine/engine.py:215-218`).
- Readers: `lookup_recipe` (`agent_system/memory/episodic.py:111-125`).

### 2.4 Which DB each entry point uses (As-Is)

| Entry point | DB | Source |
|---|---|---|
| MCP server (all memory, session and recipe tools) | global (`SQLiteStore()` default) | `agent_system/mcp/tools.py:338` |
| CLI `memory`, `session` | global | `agent_system/cli/main.py:393` and others |
| CLI `init --auto` (without `--memory-only`) | **project** `<root>/.agent/memory.db` | `agent_system/cli/main.py:457-466`, `agent_system/sdk/ingestion.py:105-111` |
| CLI `init --auto --memory-only` | global | `agent_system/sdk/ingestion.py:106-109` |
| MCP `agent_init_auto` | **project** `<root>/.agent/memory.db` | `agent_system/mcp/tools.py:712-717` |

Finding: documents indexed by `agent_init_auto` go to the project DB, but `agent_memory_search` reads the global DB. Search therefore does not see those documents. [VERIFY: whether this is intended. A-5.1 resolves it as To-Be: the global DB is authoritative and the project DB becomes a rebuildable scan index.]

---

## 3. FLOW_SKILL persistence (As-Is)

### 3.1 Plan directory `FLOW_HOME/plans/<pid>/`

`FLOW_HOME` defaults to the FLOW_SKILL repo root (`FLOW_SKILL/flow_engine/engine.py:16`). Writes go through `_atomic` (write to a temp file, then rename).

| File | Written by | Content |
|---|---|---|
| `plan.json` | `create` (`FLOW_SKILL/flow_engine/plan/lifecycle.py:300-308`) | `goal`, `repo`, `base` (HEAD sha), optional `brief`, `analysis`, `steps[]` (`id`, `title`, `reason`, `deps[]`, `files[]`, `kind`, `prompt`, `acceptance`), optional `dirty_files`. The user may edit it before approval. Approval freezes it by hash. |
| `state.json` | `create`, `approve`, `retry`, `reject`, `run`, `Ctx.save` (`lifecycle.py:304-311`, `:382-386`, `:399-407`, `:416-417`; `execute.py:376-383`) | `id`, `status`, `goal`, `created`, `parent_model`, `plan_cost_usd`, `plan_trace`, `calls[]` (role, backend, tokens), `tokens`, `steps{sid: step-event}`, `analysis_sha`; after approval also `approved`, `plan_hash`, `overlap`, `dirty_approved`; while running `started`, `heartbeat`, `cost_usd`, `retries`, `resumes`; at the end `integration`, `security`, `scout`, `review`, `verify`, `claims`, `ship`, `duration_s`, `finished`, `error`. Secrets are redacted on save (`execute.py:380`). |
| step event (`state.steps[sid]`) | `do_step` (`execute.py:104-232`) | `status`, `started`, `base`, `branch`, `attempts[]` (`n`, `gates`, `gates_ok`, `acceptance`, `agent_error`), `agent_pgids`, `backend`, `summary`, `reflection`, `claimed`, `stuck`, `recipe_used`, `recipe_recorded`, `uncommitted`, `files[]`, `commit`, `outside_plan`, `drift`, `rescues[]`, `merged`, `error`, `worktree`, `duration_s`, `previous` (on retry) |
| `analysis.md` | `claims.write_analysis` (`lifecycle.py:309`) | the planner's analysis (its sha is kept in `state.analysis_sha`) |
| `plan.md` | `create` (`lifecycle.py:313`) | the human-readable plan shown for approval |
| `journal/<sid>.jsonl` | `journal.append` (`FLOW_SKILL/flow_engine/journal.py:28-32`) | one line per attempt: `n`, `status` (`passed`, `gate-failed`, `acceptance-failed`, `agent-error`, `stuck`, `drift`), `backend`, `failed[]`, `files[]`, `summary`, `reflection`, `hash`, `error`, `drift[]`. Redacted. A half-written last line is tolerated on read (`journal.py:40-44`). |
| `report.md`, `report.json` | `report` (`FLOW_SKILL/flow_engine/plan/ship.py:224-309`) | per-step work, files, reason and evidence; the SHIP section; `report.json` = `{plan, state}` redacted |
| `STATUS.md` | `write_status` (`ship.py:368-372`) | the `where` text (derived from `state.json`) |
| `run.lock` | `engine.try_lock` (`execute.py:257`, `lifecycle.py:460`) | a single runner per plan |
| `run.log` | `spawn` (`lifecycle.py:325-333`) | stdout and stderr of the detached runner |
| `wt/_plan`, `wt/<sid>` | git worktrees (`execute.py:106-111`, `:266-272`) | branches `flow/<pid>` and `flowstep/<pid>/<sid>` |

### 3.2 Redis keys (As-Is)

| Key | Type | Fields | Writer | TTL |
|---|---|---|---|---|
| `plan:<pid>` | hash | `status`, `goal`, `cost_usd` | `_mirror` (`FLOW_SKILL/flow_engine/plan/lifecycle.py:238-244`) | `engine.TTL` = 30 days (`engine.py:19`) |
| `task:<tid>` | string (JSON) | `task_id`, `message`, `status=queued`, `timestamp`, optional `parent_model`, `workdir` | `submit` (`engine.py:78-86`) | 30 days |
| `taskstate:<tid>` | hash | `status`, `started`, `model`, `finished`, `result` (≤4000 chars), `gate`, `cost_usd`, `attempts`, `duration_ms`, token counters, `backend`, `error`, `result_file`, `cited_missing`, `workdir` | `_execute` (`engine.py:146-226`) | 30 days |

A failed `plan:<pid>` mirror write is only logged (`lifecycle.py:243-244`). Plans already work without Redis. Single tasks (`submit`, `status`, `_execute`) need Redis today. `<tid>` = `time.time_ns()` (`engine.py:81`). The listener queue is the folder `FLOW_HOME/incoming_tasks/<tid>.txt`, written via a temp file and rename (`engine.py:89-96`).

### 3.3 Engine log

`FLOW_HOME/logs/flow_engine.log`: JSON lines from `engine.log` (`engine.py:70-73`). Events include `plan_step` (`execute.py:333`), `plan` (`execute.py:357`), `exec` (`engine.py:222`) and `plan_mirror_failed` (`lifecycle.py:244`). The full answer of a single task goes to `logs/<tid>.md` (`engine.py:205-209`).

---

## 4. Concurrency (As-Is)

- **Several sub-agents writing memory.** FLOW_SKILL runs up to `FLOW_PARALLEL` steps (default 3, `execute.py:295`). Each step can call `agent-system memory recipe-record` and `index` as separate processes. SQLite allows one writer at a time. WAL, `busy_timeout=5000`, the `connect` timeout of 10 s and 5 retries with backoff absorb short contention (§2.2). The writes that must not lose updates (`record_token_usage`, ingestion) use `BEGIN IMMEDIATE`. `record_recipe` uses an atomic `ON CONFLICT ... success_count + 1` in one statement, so it needs no read-modify-write. `index_document` runs the dedupe scan in one transaction and the write in a later one (`semantic.py:384`, `:446`). Two concurrent near-duplicates can therefore both insert. [VERIFY: acceptable under A-3.6, or the dedupe and write must share one `BEGIN IMMEDIATE`.]
- **state.json.** All step threads of one runner write it through `Ctx.save` under `slock` (`execute.py:376-383`). A single runner per plan is guaranteed by `run.lock` (`execute.py:257-259`).
- **Network filesystems.** WAL needs shared memory on one host. A DB under `AGENT_SYSTEM_DB_DIR` on a network share is unsupported. [ASSUMPTION: the DB is on a local disk on both Windows and Linux (A-1.6).]

---

## 5. To-Be changes

| ID | Change | Decision |
|---|---|---|
| DB-1 | Add `PRAGMA user_version` and a numbered, forward-only migration list in `SQLiteStore._init_db`. The current guarded `ALTER`s become migration 1, and the legacy `memories`→`semantic_memories` copy becomes migration 2. Run migrations under `BEGIN IMMEDIATE`. | A-5.2 |
| DB-2 | The global DB is authoritative for memory, recipes and sessions. `<root>/.agent/memory.db` is only a scan index that can be rebuilt from the repo; `agent_init_auto` either writes to the global DB with a checkout prefix (as `--memory-only` does today) or search reads both. [VERIFY: pick one in an ADR, see ADR/.] | A-5.1 |
| DB-3 | Content dedupe: a stable hash (for example sha256 of normalized content) checked in the same transaction as the insert, so dedupe works without fastembed. Keep the cosine merge as a second level. No TTL. | A-3.6 |
| DB-4 | One-off cleanup of memories from other projects (for example ARCHITECTURE v3.0, TONG_QUAN_HE_THONG, Tracking Check, Close_workflow docs indexed from other repos). Select them by `metadata_json.checkout` or `source` outside this repo, export them first, then delete from `semantic_memories`, `memories`, `memory_vectors` and `semantic_fts` together (as `_clear_document` does). [VERIFY: the exact selector; list the candidates and get the owner's confirmation before deleting.] | A-3.6 |
| DB-5 | `plan.json` gains `models: {planner, worker, evaluator, ship}`, chosen in the orchestrator's first question. `Ctx` reads it instead of env and `parent_model`, so a resumed run uses the same models. It is part of the approval hash. | A-3.5, A-2.6 |
| DB-6 | `plan.json` gains `brief` from MCP as well as the CLI (the field already exists, `FLOW_SKILL/flow_engine/plan/lifecycle.py:301`; `create(..., brief=None)` at `:252`). | A-5.3 |
| DB-7 | Audit journal: append-only `plans/<pid>/journal/_audit.jsonl` with `ts`, `actor` (`owner` / `orchestrator` / `step:<sid>`), `action` (`approve`, `reject`, `cancel`, `pause`, `resume`, `retry`, `push`, `pr_open`, `budget_stop`, `merge_conflict_ask`, `stuck_ask`), `target` (branch, PR URL or step), `sha`, `detail`. Never rewritten. Redacted like the step journals. | A-6.3 |
| DB-8 | `state.json` stays the single source of truth. `STATUS.md`, `report.*`, the log and the Redis mirror are derived. To-Be `status` enum: `awaiting_approval`, `approved`, `running`, `paused`, `done`, `rejected`, `cancelled` (`failed` and `partial` removed). New field `reason` (string, set only while `paused`): `step_failed`, `stuck`, `merge_conflict`, `budget_exhausted`, `ship_no_go`, `partial_steps`, `plan_changed`, `runner_error`, `integration_failed`, `owner_pause`. See STATE_MACHINES.md §2. Migration: an existing `failed` or `partial` `state.json` is read as `paused` with reason `step_failed` or `partial_steps`. [ASSUMPTION: legacy mapping on read; not decided by the owner.] | A-3.2b, A-3.1, A-7.4, A-7.5 |
| DB-9 | Redis becomes optional. Without it, `task:<tid>` and `taskstate:<tid>` live as `FLOW_HOME/tasks/<tid>.json` (atomic writes), and the queue stays the `incoming_tasks/` folder. [ASSUMPTION: file layout to be fixed in the ADR.] | A-5.4 |
| DB-10 | One session per plan: `session_id = <pid>`. The session ends when the plan reaches a final state (see STATE_MACHINES.md §5). | A-3.7 |
| DB-11 | Drop the redundant index `idx_traces_task` (covered by `idx_traces_task_step`), in a numbered migration. | Optional (from code: `agent_system/storage/sqlite_store.py:126,164`) |

### Migration notes
1. Back up first. `agent-system doctor` should report `user_version` and pending migrations.
2. Existing DBs have `user_version = 0`. Migration 1 is a no-op when the guarded columns are present, so old and new code can share one DB while the migration is pending. A newer `user_version` than the code knows makes it refuse to write.
3. Migrations are forward-only. Rollback means restoring the backup file.
4. The `plan.json` and `state.json` additions are additive. Old plans without `models` fall back to the current env and `parent_model` chain.
