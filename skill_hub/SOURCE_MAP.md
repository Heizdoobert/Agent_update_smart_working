# skill_hub source map

Where each skill comes from. Originals are read only. Upper case name, so it is never offered as a skill.
`C` = `~/.claude`, `G` = `~/.gemini/config/skills`, `M` = `/mnt/second_drive`, `AR` = `M/AutoRebase/.claude/skills`, `V` = `M/AI/obsidian_vault`, `AF` = `M/automationFactory/.claude/skills`, `MEM` = `C/projects/-mnt-second-drive-Agent-system/memory`.

| Skill | Originals |
| --- | --- |
| code-mutation | earlier hub file; hub `worker.md` |
| deep-recon | earlier hub file; hub `researcher.md` |
| review-gate | earlier hub file; hub `reviewer.md` |
| rag-graph-ops | earlier hub file |
| pushback-protocol | earlier hub file |
| task-split | `C/CLAUDE.md`; hub `lead.md`; `C/skills/closed-loop-task-engine/references/three-agent-harness.md`; `MEM/model-tier-rule.md`, `operator-only-delegate.md`, `requirements-first.md` |
| root-cause | `C/skills/noodle-debugging/SKILL.md`; `G/systematic-debugging/`; `C/CLAUDE.md` |
| git-flow | `C/skills/game-git-workflow/SKILL.md` 1-4, 6, 8; `MEM/commit-convention.md` |
| release-hotfix | `C/skills/game-git-workflow/SKILL.md` 5-7 |
| flow-engine | `C/skills/closed-loop-task-engine/SKILL.md`; `flow-task --help`; `M/FLOW_SKILL/CLAUDE.md` |
| airtest-case | `AR/test-case-authoring`, `page-object-api`, `cheat-api`, `level-result-control` |
| airtest-triage | `AR/test-runner-flow`, `repo-workflow`; `G/self-healing-loop`; `V/skills/stuck_recovery.md`, `known_traps.md` |
| tracking-check | `AF/tracking-core`, `blastdom-tracking` |
| apk-reverse | `M/Ghost_melon/game_re_kit/SKILL.md`, `docs/PLAYBOOK.md`, `templates/deep_pass_brief.md` |
| ops-guard | `MEM/k8s-access-via-bastion.md`, `few-manual-steps.md`; `V/agents/safety-rules.md` |
| frontend-ui | `C/skills/noodle-interaction-design`, `noodle-make-interfaces-feel-better`, `noodle-react-best-practices`, `noodle-ts-best-practices`, `noodle-frontend-design`. Modified: condensed, rewritten in Vietnamese, design rules made to defer to the project's design system. Licences in `licenses/`: `poteto/noodle` (the copies used, MIT); upstream `wshobson/agents` and `jakubkrehel/make-interfaces-feel-better` (MIT); `vercel-labs/agent-skills` react-best-practices says `license: MIT`, author vercel, but has no licence file or copyright line to copy; `frontend-design` is Apache-2.0, its text matches Anthropic's `anthropics/skills` `skills/frontend-design` (2025-12), whose `LICENSE.txt` names no copyright holder |
