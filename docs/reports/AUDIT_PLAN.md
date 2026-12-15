# Agent_system — Full Adversarial Audit Plan (All 3 Tiers, 22 Subsystems)

**Goal:** Every subsystem gets (1) full source read, (2) targeted adversarial test that asserts CORRECT behavior, (3) runtime execution as judge, (4) fix if FAIL, (5) zero-regression verify.

## Execution Order (by risk × complexity)

### TIER 1 — HIGH RISK (7 subsystems)
| # | Subsystem | What to attack |
|---|-----------|---------------|
| T1.1 | `memory/embedder.py` | NaN/inf vectors, dimension mismatch, empty embedding, cosine overflow |
| T1.2 | `reasoning/mcts.py` | UCB selection tie, rollout budget exhaustion, goal_reached early-exit, negative reward |
| T1.3 | `reflection/llm_patcher.py` | Multi-line replacement, escape chars, idempotency, patching code containing "def fix" |
| T1.4 | `sdk/ingestion.py` (KnowledgeIngester) | Tier1/2 classification, non-UTF8, oversized, symlink loops, empty files |
| T1.5 | `sdk/scanner.py` + `sdk/registry.py` | Manifest parse, plugin isolation (one crash ≠ all crash), action name collision |
| T1.6 | `storage/sqlite_store.py` | WAL contention, retry exhaustion, concurrent writer, migration idempotency |
| T1.7 | `flow/` (task engine) | Human-gate enforcement (confirmed=false must refuse), worktree isolation, retry logic |

### TIER 2 — MEDIUM RISK (8 subsystems)
| # | Subsystem | What to attack |
|---|-----------|---------------|
| T2.1 | `metrics/` (RuntimeTelemetryCollector) | Overflow, negative values, concurrent record, session isolation |
| T2.2 | `skills/registry.py` | Skill search RRF, cache invalidation, permission scoping, symlink escape |
| T2.3 | `core/session.py` (SessionManager) | Token accounting, TTL expiry, multi-tenant isolation, concurrent record |
| T2.4 | `sdk/wizard.py` | Interactive flow edge cases, empty input, cancel mid-flow |
| T2.5 | `cli.py` / `__main__.py` | Arg parsing, exit codes, error surfacing, --strict flag propagation |
| T2.6 | `reflection/adapters/config_rules.py` | MarkdownRulesCritic, PluginManifestCritic edge cases |
| T2.7 | `memory/semantic.py` hybrid RRF fusion | Weight tuning, single-branch failure, score normalization, zero-vector |
| T2.8 | `distiller/` (if exists) | LLM distillation, prompt injection, output validation |

### TIER 3 — INTEGRATION / E2E (7 subsystems)
| # | Subsystem | What to attack |
|---|-----------|---------------|
| T3.1 | Cross-component pipeline (memory→planner→reflector→critic) | Feedback loop stability, oscillation across components |
| T3.2 | Concurrent MCP dispatches | Thread-safety of shared store under parallel tool calls |
| T3.3 | Long-running session | Memory leak over N dispatches, DB growth, telemetry accumulation |
| T3.4 | `doctor.py` | Self-diagnostic false positives/negatives |
| T3.5 | `installer.py` | Idempotency, partial-failure rollback |
| T3.6 | `memory/embedder.py` + vector search E2E | Full vector path with real embeddings |
| T3.7 | Browser/CDP (if present) | Session leak, memory growth |

## Per-subsystem protocol
1. `read_file` full source (no grep-only)
2. Identify 3-6 attack vectors from the source
3. Write adversarial tests (assert CORRECT behavior)
4. Run → runtime judges
5. If FAIL → surgical fix → re-run → PASS
6. Full suite `pytest tests/` → zero regression
7. Record in eval.md

## Deliverable
- `tests/test_tier1_adversarial.py`
- `tests/test_tier2_adversarial.py`
- `tests/test_tier3_adversarial.py`
- `eval.md` updated with all findings
