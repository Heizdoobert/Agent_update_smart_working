# Deep testing validation report — blocked checkpoint

**Status:** **HARD GATE 1 passed** for the contract; the independent Evaluator recorded **HARD GATE 2 BLOCKED / NOT ACCEPTED** in `evaluation.md`. This is an incomplete validation checkpoint, not a six-layer certification. The Planner records evidence here and does not change the Evaluator verdict.

## 1. Summary

Objective: validate unit, integration, end-to-end (E2E), property, fuzz and mutation behavior across the local `agent_system` package, using real SQLite/FTS5, filesystem, CLI and MCP stdio boundaries. Product source and public APIs are outside the Gate 1 edit allowlist. The user authorized implementation; the independent Evaluator approved the concrete Gate 1 contract before this Generator work.

Measured planning baseline: `.venv/bin/python` 3.14.10, pytest 9.2.0, mutmut 3.10.0; **662 tests collected**, then **660 passed, 1 skipped, 1 deselected in 33.08 s** in a temporary store with embedding disabled. The deselected MCP fuzz test passed separately (**1 passed in 0.38 s**) in a disposable copy because it wrote to its source corpus. These are snapshot results, not Gate 2 evidence. The historical dirty `MUTATION_REPORT.md` is excluded from the fresh verdict.

Generator added an independent A* dictionary/Dijkstra oracle and injected-defect shrink proof; actual two-connection SQLite lock retry; source-writing fuzz removal; four replay-first fuzz targets configured for 100 generated cases each with killable workers; and an MCP subprocess path. The independent Evaluator reran three focused property/lock/source-write tests (**3 passed in 2.98 s**) and later lock/corpus/timeout-probe tests (**6 passed in 6.01 s**). Generator reported a disposable injected-defect/timeout-probe run (**2 passed in 5.04 s**) and two green static-gate runs (last about 4.99 s); independent injected-defect execution remained incomplete under host load. The first all-target fuzz attempt had one graph worker timeout at case 9, `{costs:[2,6]}`, after 2 seconds; the exact case later completed in 0.173 seconds. The full-suite attempt stopped at about 20% after three failure marks (exit 130), with node IDs unknown. Later bounded diagnostic `import pytest` timed out **before collection**. All owned sessions were reported reaped. No fresh mutation campaign or three complete repeats occurred.

## 2. Coverage matrix

Codes: **B** = existing test surface included in the planning baseline, with case-level quality still to audit; **F** = Generator-reported focused evidence; **V** = independently rerun focused evidence; **P** = partial or specific gap; **U** = unmeasured/pending; **O** = optional capability unavailable or not yet run. Codes are evidence states, not whole-layer passes. Rows follow the production-source ledger in `contract.md`; detailed case IDs and skip reasons are pending.

| Production surface | Unit | Integration | E2E | Property | Fuzz | Mutation |
|---|---|---|---|---|---|---|
| `core/budget.py`, `contracts.py`, `session.py`, `truncator.py` | B | B | P | V: focused property; shrink F; other P | F: truncator 100/replay claimed | U: ≥90% target |
| `storage/sqlite_store.py` | B | V: real lock; B: reopen | B | B: idempotence | U | U: ≥90% |
| `memory/` semantic, episodic, scratchpad, embedder | B | B: FTS5/search; focused rerun U | B: ingest/search | P | U | U: ≥90%; optional embed O |
| `reasoning/` A*, MCTS, transition, graph, priors | B | B | B | F: independent A* oracle/shrink; MCTS P | F: tiny graphs 100 claimed; transient timeout | U: ≥85% |
| `mcp/` server and tools | B | F: subprocess stdio; Windows unverified | B | P | V: corpus/timeout probe; 100 generated F | U: ≥90% |
| `sdk/` scanner, ingestion, registry, contracts, installer, wizard | B | B: real filesystem/index | B | P | F: scanner/manifest 100/replay claimed | U: ≥85% |
| `skills/registry.py` | B | P | B | U | U | U: ≥85% |
| `reflection/` critic, reflector, adapters, LLM patcher | B | B | P/O: live LLM | B: critic bounds | U | U: ≥85% |
| `distillation/` and `metrics.py` | B | P | P | U | U | U: ≥85% distillation; ≥90% metrics |
| `cli/`, `doctor.py`, `flow.py`, package entry points | B | B | B/O: remote FLOW | U | U | U: ≥80% |

**Matrix completion pending:** per-file source ledger, test node IDs, Linux/macOS/Windows outcomes, exact skip reason, and explicit zero-mutant/capability exclusions. Existing tests alone cannot certify the mapped behavior.

## 3. Invariants, fuzz targets and shrink proof

Required invariants: truncation respects UTF-8 byte caps and promised JSON shape; SQLite writes are atomic/idempotent and survive reopen; FTS5 index/search/upsert has observable results; A* paths are legal and minimum-cost against a test-owned transition oracle; fixed-seed MCTS is deterministic; MCP emits valid JSON-RPC responses/errors with correct IDs and bounds; SDK scanning/ingestion is deterministic and bounded; critic verdict/score thresholds and metrics counters match contracts. Case-level assertion review is pending.

Fuzz target contract: replay all committed cases before at least 100 generated cases **each** for MCP parser, truncator, scanner/manifest and tiny reasoning graphs. Parser/planner per-case deadline 2 s, filesystem/stdio 5 s, batch 30 s, target group 300 s; a timed-out process must be killed and reaped, with seed and input saved. Generator reports `tests/test_deep_fuzz.py` plus `tests/fuzz_corpus/deep_cases.json`, corpus and timeout-probe run **5 passed**, graph-generated run **100 passed in 38.83 s**, and an injected defect shrinking to `"é"` in a disposable module copy. The independent Evaluator later reran the lock plus four corpus cases and timeout probe (**6 passed in 6.01 s**), and inspected replay order, batch/group deadlines, artifacts and unreachable graph cases after Generator fixes. The Evaluator inspected the injected-defect source: it copies the full package, reverses a truncator check, uses Hypothesis to find minimal `"é"`, and asserts the loaded module path is inside the copy. An independent execution of that proof stopped incomplete after >100 seconds under competing load; it must be rerun. Full generated-case counts and all-target fuzz completion remain pending; the graph timeout needs repeat triage.

Final attempt detail: the all-target fuzz command exited 1 in 111.37 s with eight tests passed and graph case 9 `{costs:[2,6]}` failed on the 2-second child deadline. The child process was reaped; the exact case later returned optimal cost 8 in 0.173 s. The temporary artifact was purged by later pytest temp rotation, but the traceback retains the case. Generator's disposable injected-defect plus timeout-probe command passed two tests in 5.04 s. Neither observation resolves the flake or substitutes for independent execution of the shrink proof.

## 4. Mutation report

**Fresh campaign: pending.** No new module score, tested-source path proof, complete mutant ledger, or survivor classification is available for this report draft. Historical dirty `MUTATION_REPORT.md` describes ten modules with 2,928 killed and 1,039 survived (73.8%) and 16 SIGXCPU outcomes excluded, but also says “1,501 survivors”; that inconsistency and the limited ten-module scope prevent its use as a current verdict. Earlier wildcard scoping and subprocess-source issues require a fresh exact-ID/focused-copy run.

Targets and scoring: core/storage/memory/MCP/metrics ≥90%; reasoning/SDK/skills/reflection/distillation ≥85%; CLI/doctor/FLOW/package entry points ≥80%. Ledger includes every `agent_system/**/*.py`, including package `__init__.py`, `core/contracts.py`, `memory/embedder.py`, reflection adapters and `llm_patcher.py`. Raw score = valid killed ÷ (valid killed + survived). Timeout, SIGXCPU, crash and untested remain separate; zero-mutant files show N/A. Independently approved equivalent exclusions may be shown in an adjusted score, never silently removed. A module below target or incomplete after its 30-minute attempt remains a Gate 2 failure or requires user-approved scope adjustment.

| Module/group | Valid killed | Survived | Timeout/crash/untested | Raw score | Target | Survivor triage |
|---|---:|---:|---:|---:|---:|---|
| Every source-ledger row | Pending | Pending | Pending | Pending | 90/85/80% by group | Pending independent review |

## 5. Gaps and exclusions

- **Current:** First all-target fuzz run experienced a transient 2-second graph worker timeout; one quick rerun does not establish stability. Process scheduling vs case complexity needs repeat evidence and a saved input.
- **Current:** The timeout probe's Windows-specific negative-return-code assertion was corrected to inspect an integer poll return code. Windows runtime behavior is still unverified.
- **Current:** The first full-suite attempt stopped at about 20% after three failure marks (exit 130). Node IDs were not captured. Fail-fast broad/narrow attempts also stalled before output and were interrupted. A standalone `timeout 30s .venv/bin/python -u -c 'import faulthandler; faulthandler.dump_traceback_later(8, repeat=True); import pytest; print("pytest imported", flush=True)'` exited **124** after 30 s, before collection. Three stack dumps locate waits in `.venv` pluggy/pygments/`_pytest` file reads/stat. This supports an environment I/O stall for startup attempts; it does not explain the three earlier failure marks.
- **Current:** Evaluator's independent injected-defect/timeout rerun stopped incomplete after >100 seconds with no output during competing load (exit 130); no independent pass is claimed for that rerun. The Generator reports all owned sessions reaped.
- **Current:** Fresh mutation campaign, all-module source ledger, survivor triage and score are pending. Historical mutation data is not credited.
- **Current:** Full-suite repeat runs (three fresh stores), CI macOS/Windows legs and detailed skip reasons are pending. Linux local results do not prove cross-OS behavior.
- **Capability:** Optional `fastembed` and live external FLOW/LLM paths were not exercised in the isolated BM25-only baseline. Their availability and exclusions need measured disposition.
- **Method:** Existing `tests/test_integration_boundaries.py` originally skipped a POSIX pipe test on Windows; a Generator-reported subprocess replacement awaits Windows execution. Existing `tests/test_property_invariants.py` previously shared production transition logic; the replacement oracle awaits independent review.
- **Scope:** Product source, public APIs, CI workflow and unrelated dirty report/test edits are outside this contract. Any product defect is recorded with a reproducer for separate review.

## 6. Flake and runtime evidence

| Run | Environment/result | Runtime | Status |
|---|---|---:|---|
| Planning baseline, source-writing fuzz excluded | Linux local; 660 pass, 1 skip, 1 deselect | 33.08 s | Measured, historical snapshot |
| MCP fuzz in disposable copy | Linux local; 1 pass | 0.38 s | Measured, historical snapshot |
| Generator corpus/timeout probe | Generator-reported 5 pass | 6.26 s | Provisional |
| Generator disposable defect/timeout probe | 2 pass; shrink to `"é"` | 5.04 s | Independent source inspection; execution pending |
| Evaluator focused property/lock/source-write rerun | 3 pass | 2.98 s | Independently measured focused checks |
| Evaluator lock/corpus/timeout-probe rerun | 6 pass | 6.01 s | Independently measured focused checks; Windows issue pending |
| Generator graph 100 cases | Generator-reported 100 pass | 38.83 s | Provisional |
| All-target fuzz attempt | 8 pass, 1 fail: graph case 9 `{costs:[2,6]}` timed out; child reaped; exact case later passed in 0.173 s | 111.37 s | **Flake unresolved** |
| First full-suite attempt | Three failure marks near 20%; stopped exit 130 | Pending | Incomplete; failure IDs unknown |
| Standalone `import pytest` with faulthandler | Exit 124 before collection; three dumps in `.venv` reads/stat | 30 s | Environment startup blocker; earlier failures unexplained |
| Evaluator shrink/timeout rerun | Stopped exit 130 after >100 s with no output during competing load | >100 s | Incomplete, no pass |
| Full suite runs 1–3, fresh stores | Pending | Pending | Gate 2 prerequisite |
| Three-OS CI and doctor | Pending | Pending | Gate 2 prerequisite or explicit gap |

Report p50/p95 per complete run and per fuzz target after three repeats. Preserve failure seed/corpus, stdout/stderr and process exit status. No partial run is counted as stable, and a runtime budget overrun is incomplete.

## 7. RAG Last and verdict

**Independent HARD GATE 2: BLOCKED / NOT ACCEPTED.** The planning RAG First read seven static-analysis records only. RAG Last was intended to store this blocked finding in the explicit repo-local `.agent/agent_system.db` and retrieve it by ID within a bounded CLI deadline. Its measured outcome is recorded below. No result here is a success baseline or SHIP authorization. Resumption needs diagnosis of the environment import stall, the three unidentified failure marks, the graph timeout, a full fresh mutation campaign and three complete runs, followed by independent reevaluation.

**RAG Last CLI index: BLOCKED.** Command: `timeout 30s env AGENT_SYSTEM_DB_DIR=/mnt/second_drive/Agent_system/.agent AGENT_SYSTEM_NO_EMBED=1 .venv/bin/agent-system memory index --id agent-system-deep-testing-blocked-20261211 --category engineering --content <blocked finding>`. It produced no output and exited **124** after 30 seconds. The content described Gate 2 BLOCKED, the graph timeout, unidentified failure marks, `.venv` import stall, missing mutation/repeats and unverified OS legs; it did not claim success. **CLI readback was not attempted** because indexing did not complete. Persistence is unverified; do not claim the ID exists. **RAG Last status: BLOCKED.** The RAG First read observed seven pre-existing records; no existing record was intentionally changed.
