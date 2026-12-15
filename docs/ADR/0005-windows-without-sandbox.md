# ADR 0005 — Windows runs sub-agents natively without a sandbox

- Status: Accepted, 2026-12-15
- Source: A-6.1, A-2.5, A-1.6

## Context

The only sub-agent sandbox is Linux bubblewrap (`FLOW_SKILL/flow_engine/sandbox.py:1-12`, `:39-52`). Without bwrap, nothing stops a write; the post-step `escaping_paths` check is the only guard. The owner requires Windows support (A-1.6, A-2.5), and sub-agents have full authority after approval, including commit, push and PR (A-2.4, A-2.5).

## Decision

On Windows, sub-agents run natively with no sandbox. They are limited to their own worktree by the existing post-step check, and the runner logs a warning that no sandbox is active. WSL (with bwrap) remains an optional, stronger setup.

## Consequences

- Windows offers weaker isolation than Linux: a sub-agent can read files outside its worktree and could write before the post-step check catches it.
- Secret env vars are still stripped from sub-agents.
- The warning should appear in `report.md` and the audit log (A-6.3).
- `FLOW_SANDBOX_REQUIRED=1` is opt-in and makes every acceptance command fail when no sandbox is available (`FLOW_SKILL/flow_engine/plan/execute.py:44-46`), so it must stay unset on Windows.
