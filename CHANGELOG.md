## [0.5.0] - 2026-12-05
### Added
- **Polarity-Aware Semantic Deduplication:** Implemented `_normalize_ascii` (NFKD + `đ`) and `_has_polarity_conflict` to prevent redundant indexing of opposite technical claims. Zero-LLM, zero-dependency core.
- **Per-Tool MCP Telemetry:** Added `RuntimeTelemetryCollector.snapshot()["by_tool"]` and CLI `agent-system metrics --by-tool [--json]`. Collector is in-memory per-process for MCP Servers.
- **Safe Bootstrap & Incremental Ingestion:** 
    - Pruned 11 junk directories (e.g., `node_modules`, `__pycache__`).
    - Implemented `checkout_documents` table (Composite Key: `checkout` + `rel_doc`) for multi-repo support.
    - Added `--memory-only` (zero-footprint in target repo) and `--force` flags.
    - Benchmark: Cold ingest (2.598s) $
ightarrow$ Incremental skip (0.298s), ~8.7x speedup.
- **Production Hardening & Fixes:**
    - Strict-JSON guard against `NaN`/`Inf` (`allow_nan=False`) in `core/session.py`.
    - Upgraded `doctor.py` (`memory-db` runs `PRAGMA quick_check` + table counts).
    - Fixed `WinError 32` flake on Windows in `test_storage.py`.
    - Clamped rank 4+ to UTF-8 `truncate_chars(200)`.
    - Declared `session_id` for 15 MCP tools.


1|# Changelog
2|
3|All notable changes to the `agent-system` framework will be documented in this file.
4|
5|The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
6|and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).
7|
8|---
9|
10|## [Unreleased]
11|
12|### Added
13|
14|- **Polarity-Aware Semantic Dedup** keeps similar memories separate when English or Vietnamese negation or known antonyms indicate a conflict, or when nonempty source issue keys differ.
15|- **Per-Tool MCP Telemetry** adds `agent-system metrics --by-tool` to inspect call counts, payload sizes, and budget utilization by tool in the current process.
16|
17|## [0.4.5] - 2026-12-05
18|
19|### Added
20|- **P1-1: `session_id` declared in `TOOLS_SCHEMA`** — every MCP tool now advertises an optional `session_id` field in its `inputSchema.properties` (never in `required`). Previously the dispatcher read `arguments.get("session_id")` to drive Session Token Accounting but no tool exposed the field, so MCP clients (Claude Desktop, Cursor, …) could never send it. Fully backward-compatible. Test: `test_tools_schema_all_tools_declare_optional_session_id`.
21|- **P1-2: rank 4+ insight clamp unified to character-based truncation** — `SemanticMemory._finalize_item` (rank > 3 branch) now uses `StructuralTruncator.truncate_chars(max_chars=INSIGHT_MAX_CHARS)` instead of `truncate_text(max_bytes=INSIGHT_MAX_CHARS)`. Previously a 200-*byte* budget cut Vietnamese/UTF-8 insights at ~70–100 chars; now the 200-*char* budget is honoured consistently with `reflector.py`'s `_record_insight`. Test: `test_rank4plus_insight_clamped_by_chars_not_bytes`.
22|- **Flow-task human gate in MCP** — `flow_task_submit` and `flow_plan_approve` refuse without `confirmed=true` (the agent must ask the user for model + OK first) and pass `--confirm` to the CLI; `flow_task_status`/`flow_plan_create`/`flow_plan_status` unchanged. Pairs with the flow-task `--confirm`/`FLOW_ASK_USER` gate.
23|- **Flexible flow-task model selection (Close_workflow)** — model defaults no longer hardcoded: `FLOW_CODE_MODEL`, `FLOW_GENERAL_MODEL`, `FLOW_AGY_MODEL`, `FLOW_POLICY=off` (config.toml keys `code_model`/`general_model`/`agy_model`/`policy`/`ask_user`); e.g. `qwen3.8:27B-256K` needs no code change. `flow-task doctor` reports the model settings in effect.
24|- **Memory context upgrade (256k models) + MCP egress budgets** — `ContextBudget` byte ceilings in `core/truncator.py` (`SCRATCHPAD_STEP_BYTES` 16 KB, `EPISODIC_PARENT_BYTES` 32 KB, `MCP_DEFAULT_BYTES` 16 KB, `MCP_EXPANDED_BYTES` 48 KB, `TOTAL_MEMORY_PROMPT_BYTES` 96 KB). New MCP tool **`agent_context_prepare`** (goal → budgeted `{memories, matched_skills, budget_info}`, best-memory-first ordering); `agent_memory_search` + `agent_plan` gained `detail_level = summary|expanded`; `plan` CLI gained **`--no-memory-priors`**. Parent-Child doc ingestion (`sdk/ingestion.py`) links heading chunks to a `doc_parent:<file>` parent for trace expansion. See `CAPABILITY_MAP.md` (now exists — README link is no longer a dead link).
25|- **Runtime telemetry + Session Token Accounting (`f271023`)** — `RuntimeTelemetryCollector` (RLock-guarded, 9-metric snapshot: RRF search count/latency, parent-expansion bytes, prior-hit rate, MCP dispatch count, token-budget utilization), `compute_runtime_metrics`, `get_default_telemetry` singleton, thread-safe aggregation. `SessionManager.record_token_usage` is now an **atomic read-modify-write via `BEGIN IMMEDIATE`** (fixes the lost-update race under concurrent MCP dispatch). Dispatch wiring records `record_mcp_dispatch` + per-session token accounting (stderr on failure). `agent-system metrics` surfaces a new **Runtime Telemetry** section. `SemanticMemory.search` and `MemoryPriorEstimator.estimate` accept an injectable collector.
26|- **`agent_reflect` structured JSON contract (`74985e5`)** — the MCP `agent_reflect` tool now returns `{success, status, score, artifact, message, recipe_recorded}` (was a bare artifact string; now consistent with `agent_critic`/`agent_plan`).
27|- **Monotonic Score Guard + Auto-Recipe loop + critic rules (`83d8031`)** — the reflector gained a **Monotonic Score Guard** (never regresses a higher score) + an **Auto-Recipe loop** (records a recovery recipe via `task_id`/`issue_key` on a resolved reflection), and the critic gained `BARE_EXCEPT` / `MUTABLE_DEFAULT_ARG` AST rules. `task_id`/`issue_key` threading is now supported end-to-end.
28|- **Production Hardening — Mục 3 (doctor + MCP wiring + CI gate)** — `agent_system/doctor.py`: Python floor check raised to `>=3.14` (was `>=3.9`); `memory-db` now reports the three **schema-v2 core tables** (`semantic_memories`, `recovery_recipes`, `sessions`) instead of the legacy `memories` table; new **required `schema-v2`** check verifies `semantic_memories` carries `embedding`, `source_task_id`, `source_issue_key`, `reinforcement_count`; new **`priors-smoke`** check runs one 0-LLM `MemoryPriorEstimator.estimate()` pass to prove the prior path does not raise. `MCPServer.__init__` now accepts `session_manager: SessionManager | None` and **self-constructs a `SessionManager` by default**, threading it into `CognitiveToolsDispatcher` so Session Token Accounting is on by default on the production MCP stdio path. CI (`test` job) gains an **`agent-system doctor --json`** hard gate (exits 1 on any required-check failure) on Ubuntu / macOS / Windows. Backward compatible: all original doctor keys retained, output stays JSON-serializable, and the existing 277 tests stay green.
29|- **`mypy` CI gate (blocking)** — `mypy agent_system/` with baseline flags. Pipeline: lint → mypy → test. ⚠️ **Fixed 2026-12-04:** the gate was actually **red** (4 errors in `memory/semantic.py`); now 0 across 47 source files (see Fixed below).
30|- Ruff gate extended with **pyupgrade (UP) ruleset** at `target-version = "py314"`.
31|- **`tests/test_python_floor.py`** — guard: fails with a clear message if the package is imported on Python < 3.14.
32|- `docs/specs/SPEC-mypy-fix.md`, `PLAN-mypy-fix.md`, `SPEC-python-floor-314.md`, `PLAN-python-floor-314.md`; `features.json` F-008/F-009.
33|- `agent-system doctor [--json]`: health report (DB, embeddings, MCP clients, flow-task bridge).
34|- MCP tools `flow_task_submit` / `flow_task_status` / `flow_plan_create` / `flow_plan_approve` / `flow_plan_status` and the `agent_system.flow` bridge to the FLOW_SKILL task engine (plan -> approval -> parallel sub-agents -> evidence report).
35|- Universal protocol tells agents to pass their own model id and wait for the user's OK before `flow_plan_approve`.
36|- Optional semantic search: `pip install 'agent-system[embed]'` (fastembed, `memory_vectors` table, BM25 top-up); `AGENT_SYSTEM_DB_DIR`.
37|- Opt-in LLM patcher for `reflect` (`AGENT_SYSTEM_LLM_PATCH=1`); MCP tool `agent_memory_index`.
38|> **Note:** `MCPServer` self-constructs a default `SessionManager` (and its `SQLiteStore`) on startup unless one is injected, so running the MCP server creates the local `agent_system.db` on first use. Tests pin `AGENT_SYSTEM_DB_DIR` to a temp dir to avoid touching the real store.
39|
40|### Changed
41|- **Python floor: 3.9 → 3.14** (`requires-python >=3.14`, F-009). Codebase modernized: 397 pyupgrade fixes (`list[X]`/`dict[X]`/`X | None`, `enum.StrEnum` for `CriticStatus`). CI now runs lint + mypy + tests on Python 3.14.
42|  - ⚠️ **Breaking:** Python 3.9–3.13 can no longer install/run this package.
43|
44|### Fixed
45|- **`mypy` CI gate was red (2026-12-04)** — `memory/semantic.py` hybrid-RRF loop shadowed the loop variable `item_id` as `MemoryItem` (top-25 ranked lists) then reused it as `str` (ranked_ids); mypy flagged 4 errors (assignment + `dict.get`/index). Renamed the final loop var to `rid`; behavior byte-identical, **mypy now 0 across 47 source files** (verified: ruff ✓, mypy ✓, 221 pytest ✓).
46|- **Python 3.9 import crash (latent):** `sdk/scanner.py` + `sdk/ingestion.py` used `str | Path` in runtime-evaluated positions without `from __future__ import annotations` — would fail on import for any Python < 3.10. Now annotated via `Union` + future import.
47|- `core/truncator.py` — variable shadowing in dict-branch truncated (`candidate` → `candidate_dict`); behavior unchanged, mypy-narrowing fixed.
48|- `cli/main.py` `metrics` dashboard — all entries normalized to `Metric` (no ad-hoc dicts).
49|- Installer wrote rules files with `write_text`, overwriting the user's own `~/.claude/CLAUDE.md`; it now maintains a marked block only.
50|- Installer registered the bare command `agent-system`, which GUI clients cannot resolve; it now writes the absolute launcher path.
51|- MCP recipe tools called methods that do not exist.
52|- `.venv/` was tracked in git; now ignored.
53|- **CI flake (Windows runner):** `tests/test_e2e.py` asserted the whole cognitive pipeline finishes in <1000ms of wall-clock — non-deterministic on shared, loaded runners (measured 1607ms on a healthy run; failed CI 2026-11-23 while macOS/ubuntu passed). Replaced with a generous 10s regression ceiling; sub-second remains a soft reference metric.
54|- **CI flake (Windows runner, storage):** `tests/test_storage.py::test_concurrent_store_init` left a SQLite WAL handle on the temp DB; Windows then refused the `shutil.rmtree` teardown with `WinError 32` (file in use). The `temp_db` fixture now runs `PRAGMA wal_checkpoint(TRUNCATE)` and unlinks the db/wal/shm files with retries before teardown, so the temp dir always cleans up. No-op on Linux/macOS.
55|
56|### Removed
57|- `requirements.txt` — **archived** to `Archive/requirements.txt.stale-20261120` (stale: listed fastapi/celery/redis/pydantic that the package does not import; `pyproject.toml` declares zero runtime dependencies and CI installs from it — a stale pin list is a supply-chain + audit surface).
58|
59|## [0.4.2] - 2026-10-29
60|
61|### Added
62|- **Antigravity (AGY CLI) Installer Integration**: Added `agent-system install --target agy` (or `--target antigravity`) to automatically configure `~/.gemini/config/mcp_config.json` and inject universal rules into `~/.gemini/config/rules/AGENTS.md`.
63|
64|## [0.4.1] - 2026-10-29
65|
66|### Added
67|- **Automated Client Installer (`agent_system.sdk.installer`)**: Added `agent-system install [--target {all,claude,cursor,windsurf,mcp,rules}] [--dry-run]` to automatically configure MCP server entries and inject Universal System Instructions across AI agent clients.
68|- **Inline JSON & Pipeline Flexibility**: Enhanced CLI `_read_input` to parse inline JSON strings directly in `--initial` and `--actions` without intermediate temporary files.
69|- **Multi-Format Critic Routing**: Auto-detection and routing for Markdown prompt rules (`MarkdownRulesCritic`) and plugin manifests (`PluginManifestCritic`) across CLI `agent-system critic` and MCP tool `agent_critic`.
70|- **Hierarchical Project Map (`docs/PROJECT_MAP.md`)**: Structured Level 2/3 summary index for selective context loading and subagent isolation.
71|
72|### Optimized
73|- **Rules File Synchronization**: Updated Level 1 rules files (`CLAUDE.md`, `GEMINI.md`, `AGENTS.md`) to include `agent_system.mcp` and new CLI commands (`scan`, `mcp`, `install`), strictly bounded at 3,024 bytes (<3KB) with 100/100 `MarkdownRulesCritic` score.
74|
75|## [0.4.0] - 2026-10-29
76|
77|### Added
78|- **Zero-Dependency Model Context Protocol (MCP) Server (`agent_system.mcp`)**:
79|  - `MCPServer`: Compliant JSON-RPC 2.0 stdio engine adhering to MCP Protocol Version `2024-11-05` using 100% Python standard library (`sys`, `json`, `dataclasses`).
80|  - `CognitiveToolsDispatcher`: Dispatches 8 core cognitive tools (`agent_plan`, `agent_critic`, `agent_reflect`, `agent_memory_search`, `agent_memory_recipe_record`, `agent_memory_recipe_get`, `agent_scan`, `agent_init_auto`) directly in-memory with sub-second latency ($<5$ms).
81|  - CLI subcommand: `agent-system mcp [--root PATH]` enabling native plug-and-play tool execution for Claude Desktop, Cursor, Antigravity, and Windsurf.
82|  - Documented **ADR-006** (`docs/decisions/0006-zero-dependency-mcp-server-protocol.md`) and **SPEC-mcp-server** (`docs/specs/SPEC-mcp-server.md`).
83|- **End-to-End Bidirectional Stdio MCP Test**: Added `tests/test_mcp_e2e.py` testing subprocess stdio piping and JSON-RPC handshakes.
84|
85|### Optimized
86|- **MCP Response Helper Simplification**: Unified JSON-RPC response construction across all server methods via `_json_result` and `_json_error`.
87|- **Shared Persistent Storage Instance**: Lazily cached `SQLiteStore` instance across memory tool executions in `CognitiveToolsDispatcher`, preventing file descriptor churn.
88|
89|## [0.3.0] - 2026-10-29
90|
91|### Added
92|- **Brownfield Codebase Scanner (`agent_system.sdk.scanner`)**:
93|  - `CodebaseScanner` and `ProjectManifest` contracts extracting tech stack, test frameworks, build commands, and coding conventions from Python, Node/TS, Rust, Go, and Makefile manifests.
94|  - Bounded markdown documentation parser with heading extraction and safe I/O (up to 50KB per doc).
95|- **Dual-Tier Knowledge Ingestion Engine (`agent_system.sdk.ingestion`)**:
96|  - `KnowledgeIngester` synthesizing Tier 1 rules (`.agent/rules.md` and companion `AGENTS.md`) strictly bounded to $\le 3072$ bytes via `StructuralTruncator` and scoring 100/100 on `MarkdownRulesCritic`.
97|  - Tier 2 Semantic Memory ingestion chunking documentation by H2 headings (`## `) into SQLite Store for deep on-demand retrieval.
98|- **CLI Commands for Brownfield Onboarding (`agent_system.cli.main`)**:
99|  - Added `agent-system scan [--root PATH] [--json]` for machine-readable JSON payloads (consumed by AI Agent CLIs) or human-readable project summaries.
100|  - Added `agent-system init --auto [--root PATH] [--json]` for non-interactive first-time onboarding of brownfield codebases.
101|- **ADR-005**: Documented Context Hierarchy and Active Budget Governance (<3KB) in `docs/decisions/0005-context-engineering-hierarchy-and-budget-governance.md`.
102|- **Context Budget Multi-Plugin Guard**: Added `max_bytes=3072` constraint and automatic `StructuralTruncator` trimming to `PluginRegistry.get_project_rules()`.
103|
104|### Optimized
105|- **Rules Context Compression**: Re-engineered project rules (`CLAUDE.md`, `GEMINI.md`, `AGENTS.md`) down to 2824 bytes (strictly under 3KB limit), achieving 100/100 pass score on `MarkdownRulesCritic` with zero diagnostics.
106|- **Code Simplification & Refactoring**:
107|  - Unified plugin hook dispatching in `PluginRegistry` via `_dispatch_pipe`, eliminating repetitive try-except loops across event triggers.
108|  - Extracted `_build_rule_critic_report` in `config_rules.py`, removing duplicate status and suggestion construction between `MarkdownRulesCritic` and `PluginManifestCritic`.
109|  - Simplified JSON byte calculations in `StructuralTruncator` with dedicated `_json_bytes` helper.
110|  - Replaced lambda assignments with named functions in `cli/main.py` and `astar.py` (PEP 8 compliance).
111|  - Streamlined `ActionDefinition.is_applicable` using generator expression with `all()`.
112|  - Removed unused template imports from `OnboardingWizard` scaffolding.
113|
114|## [0.2.0] - 2026-10-29
115|
116|### Added
117|- **Pluggable SDK Architecture (`agent_system.sdk`)**:
118|  - `BasePlugin`, `PluginManifest`, and `ProjectContext` contracts for external project extensibility.
119|  - `PluginRegistry` with safe dynamic module loader using `importlib.util.spec_from_file_location` and strict Path Whitelisting.
120|  - Multi-plugin support with priority-based conflict resolution and deduplication on Action names.
121|  - Plugin Hook Event Bus: added `on_before_plan`, `on_after_plan`, and `on_critic_report` hooks to `BasePlugin`.
122|- **Interactive Project Onboarding Wizard (`agent_system.sdk.wizard`)**:
123|  - `OnboardingWizard` with safe I/O (`isatty` checks) and automated rollback on `KeyboardInterrupt`/`EOFError`.
124|  - Scaffolding of `.agent/rules.md`, `agent_plugin.json`, and template `plugin.py`.
125|  - Added CLI subcommand `agent-system init`.
126|- **Configuration & Rules Critic Adapters (`agent_system.reflection.adapters.config_rules`)**:
127|  - `MarkdownRulesCritic` validating top-level headings, even markdown code fences, and context byte budgets.
128|  - `PluginManifestCritic` validating manifest JSON schema, Python identifiers, SemVer format, and rules path.
129|- **Top-level CLI Entrypoints**:
130|  - Added `agent_system/__main__.py` and `agent_system/cli/__main__.py` supporting `python3 -m agent_system` and `python3 -m agent_system.cli`.
131|- **Architecture Decision Records (ADRs)**:
132|  - Documented ADR-001 through ADR-004 in `docs/decisions/`.
133|
134|### Changed
135|- **Markdown Code Fence Preservation in StructuralTruncator**:
136|  - Automatically detects odd markdown code fences (` ``` `) when truncating under 3KB and appends a closing fence before `...[TRUNCATED]`.
137|- **CLI Planning Action Fallback**:
138|  - Parameter `--actions` in `agent-system plan` is now optional; automatically falls back to actions supplied by the active project plugin.
139|- **Lazy CLI Import**:
140|  - Refactored `agent_system/cli/__init__.py` with lazy `__getattr__` to eliminate `runpy` RuntimeWarnings.
141|
142|### Optimized
143|- **BM25 Search & Indexing Performance**:
144|  - Replaced $O(N)$ doc length summing in `PurePythonBM25.add_document` with $O(1)$ accumulator `total_doc_len` (4.18x speedup on 10,000 docs).
145|  - Implemented targeted term cleanup in document updates (27.70x speedup on 1,000 updates).
146|- **MCTS UCT Node Selection**:
147|  - Precomputed parent visit log factor at the parent node level, eliminating redundant `math.log` calls across children.
148|
149|---
150|
151|## [0.1.0] - 2026-10-28
152|
153|### Added
154|- **Core Cognitive Architecture (`agent_system.core`)**:
155|  - Data contracts: `TaskGoal`, `Plan`, `ActionStep`, `ThoughtNode`, `CriticReport`, `DiagnosticItem`, `TraceRecord`.
156|  - `StructuralTruncator` for unicode-safe and JSON-syntactic truncation (<3KB).
157|  - Cross-process `SessionManager`.
158|- **Reasoning Engines (`agent_system.reasoning`)**:
159|  - Directed Acyclic Thought Graph (`ThoughtGraph`) with cycle detection and node fusion.
160|  - Deterministic $A^*$ Planner (`AStarPlanner`).
161|  - Stochastic Monte Carlo Tree Search (`MCTSPlanner`).
162|  - Discrete `StateMachineTransitionModel` and hashable `StateNode`.
163|- **Reflection & Critic Engine (`agent_system.reflection`)**:
164|  - Composite `CriticEngine` and `SchemaCritic`.
165|  - `PythonAstCritic` auditing AST syntax, type annotations, and forbidden calls.
166|  - `SelfReflector` with bounded loop ($N \le 3$) and oscillation detection.
167|- **3-Tier Memory & Storage (`agent_system.memory`, `agent_system.storage`)**:
168|  - `EpisodicMemory` for execution traces and recovery recipes.
169|  - Hybrid `SemanticMemory` (SQLite FTS5 with pure-Python BM25 fallback).
170|  - `WorkingScratchpad` with fine-grained per-session locking.
171|  - Concurrency-hardened `SQLiteStore` (`PRAGMA journal_mode=WAL;` and `busy_timeout=5000;`).
172|- **Dynamic Skills & Batch Prompt Distillation (`agent_system.skills`, `agent_system.distillation`)**:
173|  - `SkillRegistry` with filesystem whitelisting and YAML frontmatter parsing.
174|  - `DistillationEngine` for offline Teacher-Student prompt optimization.
175|- **Unified CLI (`agent_system.cli`)**:
176|  - Subcommands: `plan`, `critic`, `reflect`, `memory`, `skill`, `session`.
177|  - Standard UNIX pipe (`stdin`/`stdout`) support.
178|