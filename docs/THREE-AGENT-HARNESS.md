# THREE-AGENT HARNESS — fused with Agent_system + standing rules

Status: **DUYỆT (user-confirmed 01/12 — hard rule, no skip)**. This file is the harness contract for this repo.
Source: "Three Agents Around One Prompt" (Anthropic-style 3-agent harness: Planner / Generator / Evaluator) + Huy's standing rules (12-step, DUYET gates, 40% compact handoff, ollama-lan only) + Agent_system engine (A*/MCTS planner, CriticEngine, memory, FLOW bridge).

## 1. Roles → where they run HERE

| Role (image) | Agent_system / FLOW binding | Output |
|---|---|---|
| **Planner** — 1-4 sentences → product spec | `flow-task interview` → `flow-task plan --brief <file> --confirmed` (maps to 12-step steps 1–7) | `plans/<id>/plan.json` + repo `spec.md` |
| **Contract** — per sprint: what is built + how tested | 12-step step 6 (spec) + 7 (plan) → **`contract.md` in the repo** | acceptance command per sprint |
| **Generator** — one feature per sprint, commit | `flow_plan_approve` → sub-agents in worktrees `flowstep/<plan>/<step>` | diff, committed per step |
| **Evaluator** — Playwright click-through + API + DB, bugs as file:line | **separate context** (delegate_task subagent or `prompt_only` FLOW step) + pytest/pgTAP + `agent-system critic --strict` | `docs/reports/eval.md` (FAIL/422 rows) |
| **Thresholds** — depth / function / design / code; any under bar → FAIL | 12-step steps 11–12 + `Độ phủ 16 bước` + SHIP decision | `report.md` |
| **Loop** — feedback back to Generator, max 3 sprints, then War-Room | retry with feedback → core-subagent-team War-Room → `agent_memory_recipe_record` | `progress.md` per sprint |

## 2. The prompt (fill 3 blanks, the rest runs as written)

```
THREE-AGENT HARNESS — {repo}
{APP/TASK IN 1-4 SENTENCES} · {STACK} · {QUALITY BAR}
01 PLANNER   Expand {TASK} into a product spec: features, user stories, design.
             Stay at product level, no implementation details. Split into sprints.
02 CONTRACT  Before each sprint, write contract.md: what gets built, how it is tested.
             The Evaluator reviews it. Iterate until both agree on "done". [DUYET gate]
03 GENERATOR Build one feature per sprint against the contract. Commit with git.
             Self-check, then hand off to QA. NEVER sign off on your own work.
04 EVALUATOR Click through the running app (Playwright MCP), like a user would.
             Test the UI, the API and the database. File every bug with file:line.
05 THRESHOLDS Grade: depth, functionality, visual design, code quality.
             Any score under {QUALITY BAR} fails the sprint. Feedback goes back.
```

## 3. Standing rules that OVERRIDE the image (non-negotiable)

0. **The mix is the DEFAULT — hard rule, NO SKIP** (user-confirmed 01/12): every non-trivial task runs on three-agent harness + Agent_system engine + AHE/ollama-lan qwen (local). Small tasks may use the light 12-step form — but rule 2 (DUYỆT gate) applies unconditionally to ALL code changes, no exceptions.
1. **12-step sequence is law.** The harness is the execution shape; the 12 steps are the order. Depth scales, sequence never changes.
2. **DUYET gates.** Step 7 (plan/contract) requires explicit "duyệt" before any Generator work. "xác nhận/chạy lại/apply" = execute. Never self-approve.
3. **Evaluator independence.** The Evaluator runs in a separate context from the Generator; its verdict is recorded like an external Evaluator and is never rewritten into "pass" by the side that built.
4. **Local LLM only.** All three roles: `custom:ollama-lan` / `qwen3.8:27b-256k`. No cloud routing.
5. **Compact handoff.** `compression.threshold 0.4`. If compaction leaves the session still ≥40%, STOP looping: write the handoff prompt (task, DONE/LEFT, files+git state, sprint number, open contracts, 12-step position) → new session → report.
6. **Budget honesty.** `FLOW_PLAN_MAX_TOKENS` per plan when it matters; unknown price = unknown cost, never 0. (Reference data from the source figure: solo $9/20min → broken app; harness $200/6h → playable; v2 $124.70/3h50m.)
7. **War-Room after 3 failed sprints** — core-subagent-team: 4 subagents, A*/MCTS fix plan, recipe recorded, re-evaluate.

## 4. Sprint files (in the repo being worked)

```
spec.md        # 01 — product spec
contract.md    # 02 — per-sprint: what / how tested / acceptance cmd
progress.md    # loop — per sprint: verdict, feedback, carry-over
eval.md        # 04 — FAIL/422 table (file:line)
report.md      # 05 — verdict, Độ phủ 16 bước, SHIP decision, rollback cmd
```

## 5. Definition of "harness ran" (verification)

- `flow-task where <plan>` shows done/failed (not stale).
- `contract.md` exists; Generator diff touched only its named files.
- `docs/reports/eval.md` has measured evidence (HTTP codes, test counts, file:line) — not "should work".
- `report.md` SHIP = GO/NO-GO as decided; MỘT PHẦN rows not relabeled OK.
- Every sub-agent run local (`backend=opencode`), none cloud.
