# API Specification — agent-system

Status: Draft for HARD GATE 2 · Date: 2026-12-15 · Baseline: agent-system `main` @ 806268c; FLOW_SKILL `feature/orchestrator-route` @ b582a35 `[VERIFY: against FLOW_SKILL main faa9fc3]`.

Labels: **As-Is** = implemented (cites code); **To-Be** = decided in discovery (cites `A-x.y` from [REQUIREMENTS_LEDGER.md](REQUIREMENTS_LEDGER.md)). Architecture context: [ARCHITECTURE.md](ARCHITECTURE.md). Who may call what: [RBAC_MATRIX.md](RBAC_MATRIX.md).

Three interfaces:

1. MCP server (JSON-RPC 2.0 over stdio) — §1, §2.
2. `agent-system` CLI — §3.
3. `flow-task` CLI as used by the bridge — §4.

---

## 1. MCP transport (As-Is)

- Started by `agent-system mcp [--root DIR]` (`agent_system/cli/main.py:605-606`).
- Newline-delimited JSON-RPC 2.0 on stdin/stdout. Protocol version `2024-11-05` (`agent_system/mcp/server.py:15`).
- No authentication, no rate limit. Trust comes from the parent process (A-6.7).

| Method | Behaviour | Evidence |
|---|---|---|
| `initialize` | Returns `protocolVersion`, `capabilities`, `serverInfo` (name, version) | `agent_system/mcp/server.py:76-88` |
| `notifications/initialized` | No response | `agent_system/mcp/server.py:71` |
| `ping` | Empty result | `agent_system/mcp/server.py:89` |
| `tools/list` | The 15 tool definitions of §2 | `agent_system/mcp/server.py:92` |
| `tools/call` | `params = {name, arguments}`; result `{content:[{type:"text", text}], isError}` | `agent_system/mcp/server.py:95-120` |

Errors:

| Code | When | Evidence |
|---|---|---|
| `-32700` | Message is not valid JSON | `agent_system/mcp/server.py:60` |
| `-32600` | Message is not a JSON object | `agent_system/mcp/server.py:63` |
| `-32602` | `tools/call` params is not an object | `agent_system/mcp/server.py:101` |
| `-32601` | Unknown method | `agent_system/mcp/server.py:122` |
| `isError: true` | Tool raised (including unknown tool name: `Unknown tool: '<name>'`); text is `Error executing tool '<name>': <message>` | `agent_system/mcp/server.py:111-120`, `agent_system/mcp/tools.py:347-349` |

Soft errors (for example `error: empty goal`) are returned as normal text with `isError: false`.

### 1.1 Common rules for every tool (As-Is)

- Every tool accepts an optional `session_id` (string, never required). When present and a `SessionManager` is wired, the output bytes are added to that session's token accounting (`agent_system/mcp/tools.py:297-308`, `:362-375`).
- Output is byte-bounded and JSON-safe: 16 384 bytes by default; 49 152 bytes for `agent_context_prepare` and for `agent_memory_search` with `expand_parents=true` or `detail_level="expanded"` (`agent_system/mcp/tools.py:381-389`, `agent_system/core/truncator.py:26-27`). JSON output is truncated structurally and stays valid JSON (`agent_system/mcp/tools.py:392-401`).
- Each dispatch is recorded in runtime telemetry, best-effort (`agent_system/mcp/tools.py:355-359`).

## 2. MCP tools (As-Is)

Schemas are in `TOOLS_SCHEMA` (`agent_system/mcp/tools.py:39-288`). Handlers are `_tool_<name>` methods.

### 2.1 Reasoning and reflection

#### `agent_plan` — schema `:41`, handler `:467`

| Field | Type | Req | Notes |
|---|---|---|---|
| `initial` | object | yes | Initial state attributes |
| `goal_key` | string | yes | Attribute that marks the goal |
| `goal_value` | any | no | Default `true` |
| `method` | `astar` \| `mcts` | no | Default `astar` |
| `actions` | object[] | no | `{name, cost, preconditions, effects}` |
| `use_memory_priors` | boolean | no | Default `true` |

Output (JSON text): `{plan_id, score, step_count, steps:[{step_id, action, params}], memory_warnings?}`. Unreachable goal: `{plan_id:null, status:"unreachable", score:0.0, step_count:0, steps:[], warnings}` (`agent_system/mcp/tools.py:524-550`).

#### `agent_critic` — schema `:76`, handler `:552`

| Field | Type | Req | Notes |
|---|---|---|---|
| `code` | string | yes | Artifact to audit |
| `language` | `auto` \| `python` \| `json` \| `markdown` \| `manifest` \| `text` | no | Default `auto` |
| `strict` | boolean | no | Require full type annotations (Python) |

Output: `{status, score, summary, diagnostics:[{code, message, severity, line}], suggestions}` (`agent_system/mcp/tools.py:586-595`).

#### `agent_reflect` — schema `:99`, handler `:597`

| Field | Type | Req | Notes |
|---|---|---|---|
| `code` | string | yes | Python artifact to repair |
| `max_iterations` | integer | no | Default 3, capped at 5 (`agent_system/mcp/tools.py:599`) |
| `task_id` | string | no | Links the persisted insight |
| `issue_key` | string | no | Records an auto-recovery recipe |

Output: `{success, status, score, artifact, message, recipe_recorded}` (`agent_system/mcp/tools.py:619-627`). The LLM patcher is used only when `AGENT_SYSTEM_LLM_PATCH=1`.

Known As-Is defect: the repaired artifact loses its trailing newline (`agent_system/reflection/reflector.py:312`). To-Be: fixed (A-4.2).

### 2.2 Memory

#### `agent_memory_search` — schema `:125`, handler `:629`

| Field | Type | Req | Notes |
|---|---|---|---|
| `query` | string | yes | |
| `category` | string | no | Filter |
| `top_k` | integer | no | Default 5, clamped to 1..10 (`agent_system/mcp/tools.py:632`) |
| `expand_parents` | boolean | no | Expand top results with parent trace/recipe |
| `detail_level` | `summary` \| `expanded` | no | `expanded` implies `expand_parents` |

Output: JSON array of `{item_id, score, category, content, source_task_id, source_issue_key, reinforcement_count}` (`agent_system/mcp/tools.py:404-414`).

#### `agent_memory_index` — schema `:156`, handler `:647`

| Field | Type | Req | Notes |
|---|---|---|---|
| `text` | string | yes | Truncated to 4096 bytes |
| `task_id` | string | no | Default `bridge` |
| `issue_key` | string | no | |

Stored with `category = "core_knowledge"` and id `ins-<12 hex>`. Output: `indexed 1`, or `error: empty text` (`agent_system/mcp/tools.py:647-662`).

To-Be: indexing deduplicates by content (A-3.6). See [DATABASE_DESIGN.md](DATABASE_DESIGN.md).

#### `agent_memory_recipe_record` — schema `:169`, handler `:664`

Input `{key: string (req), recipe: string (req)}`. Output `Successfully recorded recovery recipe for key '<key>'.`

#### `agent_memory_recipe_get` — schema `:181`, handler `:671`

Input `{key: string (req)}`. Output: the recipe text, or `No recipe found for key '<key>'.`

#### `agent_context_prepare` — schema `:247`, handler `:729`

| Field | Type | Req | Notes |
|---|---|---|---|
| `goal` | string | yes | |
| `root` | string | no | Project root for skill lookup; default server root |
| `detail_level` | `summary` \| `expanded` | no | Default `expanded` |

Output: `{goal, detail_level, memories:[...top 5, best first, second-best last], matched_skills, budget_info:{bytes_used, budget_bytes}}`; `{error:"empty goal"}` on empty goal (`agent_system/mcp/tools.py:729-769`).

### 2.3 Project onboarding

#### `agent_scan` ("Folder Agent", A-3.0) — schema `:264`, handler `:706`

Input `{root?: string}` (default server root). Output: JSON manifest from `CodebaseScanner.scan()` (stack, test runner, rules). Read-only.

#### `agent_init_auto` — schema `:277`, handler `:712`

Input `{root?: string}`. Scans, then writes Tier-1 rules and indexes Tier-2 docs. Output: `{status:"SUCCESS", rules_path, rules_bytes, chunks_indexed, manifest}`. **Writes** to the target project (`.agent/rules.md`, project store).

### 2.4 FLOW bridge

All five call `flow.run(...)`, which executes `flow-task` and returns combined stdout+stderr as text (`agent_system/flow.py:21-26`). If `flow-task` is not found: `error: flow-task not installed (install FLOW_SKILL, or set FLOW_TASK_BIN)`. Default subprocess timeout 60 s; `plan` uses 400 s. A timeout raises, which surfaces as `isError: true`.

| Tool | Schema / handler | Input | Gate | Runs |
|---|---|---|---|---|
| `flow_task_submit` | `:192` / `:677` | `message` (req), `model`, `confirmed` | Refuses unless `confirmed === true`; returns `awaiting your OK: ...` | `flow-task enqueue <message> [--model m] --confirm` |
| `flow_task_status` | `:205` / `:687` | `task_id` (req) | — | `flow-task status <task_id>` |
| `flow_plan_create` | `:214` / `:690` | `goal` (req), `model` | — (nothing runs) | `flow-task plan <goal> [--model m]`, timeout 400 s |
| `flow_plan_approve` | `:226` / `:697` | `plan_id` (req), `confirmed` | Refuses unless `confirmed === true` | `flow-task approve <plan_id> --confirm` |
| `flow_plan_status` | `:238` / `:703` | `plan_id` (req) | — | `flow-task status <plan_id>` |

Empty `message` / `goal` returns `error: empty message` / `error: empty goal`.

The `confirmed` gate is a boolean. It does not identify who confirmed. The tool description instructs the LLM to set it only after the owner's explicit OK.

## 3. `agent-system` CLI (As-Is)

Entry point `agent-system` = `agent_system.cli.main:main`; also `python -m agent_system`. Parser at `agent_system/cli/main.py:557-710`.

| Command | Arguments | Purpose |
|---|---|---|
| `--version` | — | Print version |
| `doctor` | `--json` | Health report; non-zero on any required failure (CI gate) |
| `install` | `--target all\|agy\|antigravity\|claude\|cursor\|windsurf\|hermes\|opencode\|mcp\|rules` (default `all`), `--dry-run`, `--print-instruction`, `--json` | Write MCP client configs and the system instruction |
| `init` | `--target-dir`, `--root`, `--auto`, `--json`, `--force`, `--memory-only` | Bootstrap project rules and memory |
| `scan` | `--root` (default `.`), `--json` | Print scan manifest |
| `mcp` | `--root` (default `.`) | Run the MCP stdio server |
| `plan` | `--initial PATH\|-`, `--actions`, `--goal-key` (req), `--goal-value`, `--method astar\|mcts`, `--simulations 50`, `--max-depth 15`, `--no-memory-priors` | A*/MCTS planner |
| `critic` | `--file PATH\|-`, `--language auto\|python\|json\|markdown\|manifest\|text`, `--strict` | Static audit |
| `reflect` | `--file`, `--max-iterations 3`, `--strict`, `--output-code`, `--task-id`, `--issue-key` | Self-repair loop |
| `memory index` | `--id` (req), `--content` (req), `--category general` | Index a document |
| `memory search` | `--query` (req), `--category`, `--top-k 3`, `--expand-parents` | Search semantic memory |
| `memory recipe-record` | `--key` (req), `--recipe` (req) | Record a recovery recipe |
| `memory recipe-get` | `--key` (req) | Look up a recipe |
| `skill list` | `--root-dir` | List skills |
| `skill get` | `--name` (req), `--root-dir` | Skill details |
| `skill inject` | `--names` (req, comma-separated), `--max-bytes 3072`, `--root-dir` | Bounded skill prompt |
| `session list` | — | List sessions |
| `session get` | `--id` (req) | Read a session |
| `session set` | `--id`, `--key`, `--value` (all req) | Set a session key |
| `session delete` | `--id` (req) | Delete a session |
| `metrics` | `--json`, `--by-tool`, `--context-pct N` | KPI dashboard |

FLOW_SKILL depends on `memory search`, `memory recipe-record` and `memory index` (`FLOW_SKILL/flow_engine/bridge_client.py:94`, `:126`). Changing their flags is a breaking change for FLOW.

## 4. `flow-task` CLI (As-Is, subset)

Dispatch at `FLOW_SKILL/flow_engine/cli.py:94-217`. Only the commands the bridge or the orchestrator use are listed.

| Command | Purpose | Evidence |
|---|---|---|
| `plan <goal> [--model m] [--brief FILE [--confirmed]]` | Draft a plan; prints plan text and id | `cli.py:127-135` |
| `interview-step <goal> [--qa FILE] [--model m]` | One interview round for an agent (no TTY needed) | `cli.py:144-145` |
| `show <pid>` | Print a plan | `cli.py:149-151` |
| `approve <pid> --confirm [--wait] [--allow-dirty]` | Freeze hash, spawn the runner | `cli.py:152-158` |
| `retry <pid>` | Re-run non-done steps (`failed`/`partial` plans; To-Be: `paused` plans only, A-7.2) | `cli.py:159-162`, `plan/lifecycle.py:397` |
| `reject <pid>` | Mark `rejected` | `cli.py:163-165` |
| `run <pid>` | Run a plan in the foreground (the runner) | `cli.py:166-169` |
| `status <pid\|tid>` | JSON status of a plan (if `state.json` exists) or a single task | `cli.py:192-197` |
| `report <pid>` | Print `report.md` | `cli.py:170-172` |
| `plans` | List plans with status | `cli.py:187-191` |
| `recover` | Resume orphaned runs | `cli.py:183-186` |
| `clean [--older-than DAYS] [--result-branches]` | Remove worktrees/branches of finished plans | `cli.py:173-182` |
| `enqueue <message> --model m --confirm` | Queue a single task (Redis) | `cli.py:198-202` |
| `listen` | Serial listener for queued tasks | `cli.py:121-122` |
| `doctor`, `gate [dir]`, `route <goal>`, `selftest`, `bench`, `where` | Diagnostics and routing | `cli.py:107-148` |

Plan status JSON (`flow-task status <pid>`): `{id, status, steps:{sid: status}, ..., heartbeat_age_s}` (`FLOW_SKILL/flow_engine/plan/execute.py:486-489`).

Errors print `plan error: ...` or `Failed to reach Redis: ...` on stderr with exit code 1 (`cli.py:209-214`).

## 5. To-Be interface changes

| ID | Change | Interface | Source |
|---|---|---|---|
| API-01 | `flow_plan_create` gains `brief` (object: the interview result) and `models` (object: role → model id for `planner`, `worker`, `evaluator`, `ship`). The bridge passes `brief` through the existing `flow-task plan --brief FILE` path. | MCP | A-5.3, A-3.5 |
| API-02 | Chosen models are stored in `plan.json` so `retry`/`recover` reuse them. | FLOW file format | A-3.5 |
| API-03 | FLOW calls `agent_scan` (via the `agent-system scan --json` CLI `[ASSUMPTION: CLI rather than MCP, matching the existing bridge_client pattern]`) at plan creation. | FLOW → agent-system | A-5.7 |
| API-04 | New plan commands for `cancel` and `pause`/`resume` and the matching MCP tools `[ASSUMPTION: names flow_plan_cancel, flow_plan_pause, flow_plan_resume; not decided]`. `cancel` is accepted from `awaiting_approval`, `approved`, `running` and `paused` and refused from `done`, `rejected`, `cancelled`. `resume` (and `retry`) are accepted only from `paused`. Behaviour per [STATE_MACHINES.md](STATE_MACHINES.md) §2. | MCP + CLI | A-3.1, A-4.5, A-7.2, A-7.3 |
| API-05 | `flow_plan_status` reports only the To-Be states `awaiting_approval`, `approved`, `running`, `paused`, `done`, `rejected`, `cancelled`; when `paused` it also returns `reason` (`step_failed`, `stuck`, `merge_conflict`, `budget_exhausted`, `ship_no_go`, `partial_steps`, `plan_changed`, `runner_error`, `integration_failed`, `owner_pause`) and, for `ship_no_go`, the blockers. It never returns `failed`, `partial` or `blocked`. | MCP | A-3.2, A-7.4, A-7.5 |
| API-06 | Approval is accepted only for the owner. The current boolean cannot express identity; mechanism `[VERIFY: not decided]`. | MCP | A-2.4 |
| API-07 | Plan end pushes `flow/<pid>` and opens one PR to `main`; the PR URL appears in status and `report.md`. | FLOW | A-2.5, A-3.4 |
| API-08 | Privileged actions (approve, push, PR, cancel, budget stop) are appended to a JSON-lines audit log. | FLOW file format | A-6.3 |
| API-09 | `flow_task_submit` description drops local-model examples (`qwen3.8:27B-256K`) once the local backend is removed. | MCP | A-2.6 |

Backward compatibility: all To-Be MCP fields are optional additions, so existing clients keep working.
