# RBAC Matrix

Status: Draft for HARD GATE 2. Branch `docs/srs-architecture` (base `origin/main` 806268c).

Who may do what in agent-system + FLOW_SKILL. There is one human (A-1.1), so "roles" are the owner plus the agent roles that act on the owner's behalf. See [SRS.md](SRS.md) for the requirements and [STATE_MACHINES.md](STATE_MACHINES.md) for the plan and step states the actions move between.

## Actors

| Actor | What it is | Source |
|---|---|---|
| Owner | The single human user; sole approver and sole merger to `main` | A-1.1, A-2.4, A-3.4 |
| LLM orchestrator | The Claude Code (or similar) session that takes a task, interviews the owner, creates the plan and asks for approval | A-2.2 |
| Python runner | `flow-task run <pid>` (`FLOW_SKILL/flow_engine/plan/execute.py`), executes an approved plan | A-2.2; `FLOW_SKILL/flow_engine/plan/lifecycle.py:325` |
| Sub-agent | One-shot CLI process (claude, agy, opencode, hermes) that executes one plan step in its own worktree | A-2.5, A-5.5 |
| CI | GitHub Actions workflow on push/PR | R-04 |

## Enforcement today

There is **no identity check** anywhere. The MCP server trusts its stdio parent (A-6.7). The approval gate is an argument: `flow_plan_approve` and `flow_task_submit` refuse unless `confirmed` is `true` (`agent_system/mcp/tools.py:681`, `agent_system/mcp/tools.py:698`), and the FLOW CLI requires `--confirm` or a TTY (`FLOW_SKILL/flow_engine/cli.py:152-153`). Any agent that can call the tool can pass `confirmed=true`. "Only the owner approves" is therefore a rule the orchestrator must follow, not something the code enforces. **Gap**: tracked as BR-01 in SRS.md.

## Matrix

Legend: **Y** allowed, **N** not allowed, **G** allowed only after the owner's plan approval, **—** not applicable. "As-Is enforced by" names the mechanism that holds today; "none" means the To-Be rule is policy only.

| Action | Owner | LLM orchestrator | Python runner | Sub-agent | CI | As-Is enforced by | Source |
|---|---|---|---|---|---|---|---|
| Create plan | Y | Y | N | N | N | none (any MCP caller) | A-2.2; `agent_system/mcp/tools.py:690` |
| Approve plan | Y | N (asks owner, then calls tool on owner's OK) | N | N | N | `confirmed=true` argument only, no identity | A-2.4; `agent_system/mcp/tools.py:698` |
| Reject plan | Y | N (only on owner's instruction) | N | N | N | none | `FLOW_SKILL/flow_engine/plan/lifecycle.py:414` |
| Run step | N | N | G | G (own step only) | N | plan hash frozen at approval, rechecked before run | A-2.4; `FLOW_SKILL/flow_engine/plan/lifecycle.py:382`; `FLOW_SKILL/flow_engine/plan/execute.py:252` |
| Commit | Y | N (A-7.1) | G (merge commits into `flow/<pid>`) | G (own worktree branch `flowstep/<pid>/<sid>`) | N | worktree isolation; bwrap on Linux only | A-2.5, A-7.1; `FLOW_SKILL/flow_engine/sandbox.py:3-10` |
| Push | Y | N (A-7.1) | G | G | N | none | A-2.5, A-7.1 |
| Open PR | Y | N (A-7.1) | G | G | N | none | A-2.5, A-3.4, A-7.1 |
| Merge to `main` | Y | N | N | N | N | none (GitHub branch protection [VERIFY]) | A-3.4 |
| Cancel plan (from `awaiting_approval`, `approved`, `running` or `paused`) | Y | Y (on owner's instruction) | N | N | N | not implemented (To-Be state; As-Is only `reject` before approval) | A-3.1, A-4.5, A-7.3 |
| Pause plan | Y | Y (on owner's instruction) | Y (automatic on any step failure, stuck step, merge-conflict rescue failure, budget exhaustion, SHIP NO-GO, unfinished steps or changed `plan.json`) | N | N | not implemented (To-Be state) | A-3.1, A-4.4, A-7.2, A-7.5 |
| Resume or retry a `paused` plan | Y | Y (on owner's instruction) | N | N | N | As-Is: `flow-task retry` from `failed`/`partial` only; To-Be: from `paused` only | A-7.2; `FLOW_SKILL/flow_engine/plan/lifecycle.py:397` |
| Move a plan to a failure state | N (cancel instead) | N | N | N | N | As-Is: runner sets `failed` automatically; To-Be: no such state | A-7.2, A-7.4 |
| Resolve stuck step / failed merge rescue (plan is `paused`) | Y | N (must ask owner) | N | N | N | none | A-3.3, A-4.6, A-7.2 |
| Edit memory (index, recipe-record) | Y | Y | Y (records recipes) | Y (via agent-system CLI) | N | none | `agent_system/mcp/tools.py:647,664`; `FLOW_SKILL/flow_engine/plan/execute.py:182-183` |
| Delete other-project memory | Y | Y (on owner's instruction) | N | N | N | not implemented | A-3.6 |
| Write docs (in a worktree, without committing) | Y | Y (on owner's instruction; commits follow A-7.1) | G | G | N | none | A-0 (owner instructed doc generation in the discovery session); A-2.5 for G |
| Run tests / gates | Y | Y | Y | Y | Y | — | R-04 |

## Diagram

```mermaid
flowchart LR
    Owner((Owner))
    Orch[LLM orchestrator]
    Runner[Python runner]
    Sub[Sub-agents, at most 3 concurrent]
    Main[(main branch)]
    Flow[(flow/pid branch)]

    Owner -- "task + model choice" --> Orch
    Orch -- "plan for approval" --> Owner
    Owner -- "approve (confirmed=true, policy only)" --> Orch
    Orch -- "flow_plan_approve" --> Runner
    Runner -- "spawn per step" --> Sub
    Sub -- "To-Be A-2.5: commit / push" --> Flow
    Runner -- "merge steps, To-Be A-3.4: open PR" --> Flow
    Flow -- "To-Be A-3.4: PR" --> Owner
    Owner -- "merge (only owner)" --> Main
    Runner -- "To-Be A-7.2: plan paused, reason" --> Owner
    Owner -- "resume / retry / cancel" --> Orch
```

## Gaps

1. No identity check on approval (`confirmed=true`). Any agent can approve. Policy only.
2. No enforcement that sub-agents never merge to `main` beyond what GitHub branch protection provides [VERIFY whether protection is enabled on `main`].
3. `cancelled` and `paused` states do not exist yet, and the runner still moves plans to `failed`/`partial` automatically (A-3.1, A-7.2, A-7.3).
4. The orchestrator is not technically prevented from committing or pushing; A-7.1 is policy only.
5. No sandbox on Windows; worktree confinement is the only guard there (A-6.1, `FLOW_SKILL/flow_engine/sandbox.py:10`).
6. No audit log of approvals, pushes and PRs (A-6.3).
