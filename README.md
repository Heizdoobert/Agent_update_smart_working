<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/readme/hero-dark.svg">
  <img src="docs/assets/readme/hero-light.svg" width="100%" alt="Agent System: a pixel-art farm. The farmhouse is a terminal, six small villagers stand behind rows of growing crops.">
</picture>

# Agent System

Two tools in one repository, both for people who work with AI coding agents:

- **`agent-system`**: a command line and an MCP server (no runtime dependencies on Linux) that give an agent memory, planning, and a check of its work before delivery.
- **`agent-top`**: one terminal window that shows the agents that are live on this computer, lets you start and talk to Claude Code, Codex and OpenCode sessions, and can run a team of six roles.

They run on Linux and Windows. **macOS is not supported or tested.**

**Current release: v0.5.1.** See [CHANGELOG.md](CHANGELOG.md).

[Install](#install) · [Core flow](#core-flow) · [Memory](#memory-3-tier--context-budgeting) · [Modules](#modules) · [Team](#the-team) · [agent-top](#agent-top-terminal-dashboard) · [Supervisor](#supervisor) · [Windows](#windows-notes) · [Docs](#docs)

## Install

Linux, one command, no sudo. It needs `git`, and installs this repo and [Close_workflow](https://github.com/Heizdoobert/Close_workflow) next to it:

```bash
git clone https://github.com/Heizdoobert/Agent_update_smart_working.git ~/agent-system/Agent_system \
  && ~/agent-system/Agent_system/install.sh
```

Then open a new shell (or add `~/.local/bin` to `PATH`) and run `agent-top`. To start a conversation there you need at least one of the `claude`, `codex` or `opencode` CLIs installed and logged in; see [First steps](#first-steps).

Update: run `install.sh` again. `install.sh --check` changes nothing and lists what is installed, missing or outdated.

<details>
<summary><b>What the installer sets up</b></summary>

It sets up:

- Python 3.14 when it is missing (a private copy, via uv);
- both packages, with the `symbols` extra (tree-sitter) for the grep symbol hook;
- the commands `agent-system`, `flow-task` and `agent-top`, the MCP server and the Claude Code hooks;
- with Docker also Redis and a local n8n. The n8n login is `owner@agent-system.local`, its password is in `~/.config/agent-events/n8n_owner_password`.

Secrets are generated with mode 600 and never printed. A checkout with uncommitted changes or not on `main` is refused. Changed user files
are kept in `~/.local/state/agent-system/backup-*`.

</details>

<details>
<summary><b>Install by hand, or on Windows</b></summary>

Needs Python **>=3.14**. Run this inside a clone of the repo:

```bash
pip install -e ".[embed,symbols]"   # embed = vector search (else BM25 only); symbols = grep hook for ts, js, go, cs (else .py only)
agent-system install --target mcp     # register MCP: Claude Desktop, Cursor, Windsurf, Antigravity, Hermes, OpenCode
agent-system install --target hooks   # Claude Code hooks: events for agent-top and n8n, symbols for grep
agent-system doctor              # health: Python, memory DB, embeddings, MCP clients, flow-task
```

`--target mcp` does not cover Claude Code and Codex themselves: `claude mcp add --scope user agent-system -- agent-system mcp`, `codex mcp add agent-system -- agent-system mcp`.

</details>

<details>
<summary><b>Environment variables</b></summary>

- `AGENT_SYSTEM_DB_DIR`: folder of the database. Without it, a folder below a project with `.agent/memory.db` or `.agent/rules.md` uses that project's `.agent/memory.db`, else `~/.agent_system/agent_system.db`
- `AGENT_SYSTEM_NO_EMBED=1`: force BM25
- `AGENT_SYSTEM_LLM_PATCH=1`: `reflect` may call Claude to patch what the rule-patcher cannot.
  - The artifact source is sent to the Anthropic API via the `claude` CLI.
  - Output is accepted only if it adds no new imports or calls, so it cannot repair syntax errors and rejects fixes that add or change calls.
  - That AST check is a best-effort heuristic, not a security boundary: accepted output is untrusted, is flagged `llm_patched`/`requires_review`, and must be reviewed before use.

</details>

## Core flow

<p align="center">
<img src="docs/assets/readme/core-flow.svg" width="720" alt="Four garden beds in a row. Plan: seeds. Critic: sprouts. Reflect: plants in flower. Output: ripe fruit.">
</p>

1. **Plan.** A* or MCTS finds the steps to the goal.
2. **Critic.** Static rules score the result.
3. **Reflect.** Problems are repaired where possible and scored again, in at most 5 rounds.
4. **Output.** Every output passes Critic before delivery.

## Memory (3-tier) + Context budgeting

Three-tier memory with hybrid retrieval (FTS5 BM25 + optional vectors, RRF fusion):

- **Semantic** — `semantic_memories` + `memory_vectors` + `semantic_fts`. Parent-Child ingestion: docs split by heading into short "child" insights, each linked to a `doc_parent:<file>` parent for trace expansion.
- **Episodic** — recovery recipes, keyed lookup, scoped per checkout (`checkout_recipes`, with untagged `recovery_recipes` as fallback).
- **Scratchpad** — per-step observation, clamped at `SCRATCHPAD_STEP_BYTES`.

<details>
<summary><b>Byte budgets (<code>ContextBudget</code>)</b></summary>

**`ContextBudget`** (`core/truncator.py`) — the byte ceilings:

| Constant | Bytes | Use |
|---|---|---|
| `INSIGHT_MAX_CHARS` | 200 ch | rank-4+ insight clamp in prompts |
| `SCRATCHPAD_STEP_BYTES` | 16 384 | one scratchpad observation |
| `EPISODIC_PARENT_BYTES` | 32 768 | expand one parent trace/recipe |
| `MCP_DEFAULT_BYTES` | 16 384 | default MCP tool egress |
| `MCP_EXPANDED_BYTES` | 49 152 | ceiling of `agent_context_prepare` and of an expanded `agent_memory_search` |
| `TOTAL_MEMORY_PROMPT_BYTES` | 98 304 | total memory injection ceiling |
| `RETRIEVAL_ITEM_BYTES` | 3 072 | one retrieved memory, skill or recipe over MCP |
| `RETRIEVAL_PAYLOAD_BYTES` | 9 216 | one whole answer of `agent_memory_search` or `agent_context_prepare` |

</details>

<details>
<summary><b>MCP tools and telemetry</b></summary>

All results are cut to a byte budget. JSON results stay valid JSON; `agent_memory_index` and the two recipe tools answer in plain text.

- **`agent_context_prepare`**: goal to `{memories, matched_skills, budget_info}`, best memory first, second-best last; `detail_level = summary|expanded` (`expanded`, the default, expands parents).
- **`agent_memory_search`**: `detail_level` / `expand_parents` return parent context, still within the retrieval budget.
- **`agent_reflect`**: returns `{success, status, score, artifact, message, recipe_recorded}`.
  - A Monotonic Score Guard never replaces a result with a lower-scoring one.
  - When a reflection resolves, a recovery recipe is recorded under `task_id`/`issue_key`.
- **Memory-guided planning priors** — `agent_plan` reads recipes + semantic memory into A*/MCTS priors; CLI `plan --no-memory-priors` to disable.
- **Polarity Guard** keeps similar memories separate when English or Vietnamese negation or a recognized antonym signals opposing instructions. Distinct nonempty issue keys also prevent a merge.
- **Per-tool MCP telemetry** — `agent-system metrics --by-tool` shows call counts, payload sizes, and budget utilization by tool for dispatches observed in the current process. A fresh CLI process can show an empty breakdown.
- **Session Token Accounting** — on by default on the MCP stdio path. `MCPServer` self-constructs a `SessionManager` (or accepts an injected one) and threads it into the dispatcher; dispatches carrying a `session_id` persist token usage (atomic `BEGIN IMMEDIATE`) to the `sessions` table. `agent-system metrics` surfaces a **Runtime Telemetry** section (9 metrics from `RuntimeTelemetryCollector`).

</details>

## Modules

| Module | What is in it |
|---|---|
| <img src="docs/assets/readme/slot-core.svg" width="44" height="44" alt="Scroll"><br>`core/` | contracts, truncator (`ContextBudget`), session |
| <img src="docs/assets/readme/slot-reasoning.svg" width="44" height="44" alt="Compass"><br>`reasoning/` | AStarPlanner, MCTSPlanner, ThoughtGraph, `priors.py` (memory-guided priors) |
| <img src="docs/assets/readme/slot-reflection.svg" width="44" height="44" alt="Mirror"><br>`reflection/` | CriticEngine + adapters, SelfReflector |
| <img src="docs/assets/readme/slot-memory.svg" width="44" height="44" alt="Chest"><br>`memory/` | Episodic (recipe), Semantic (FTS5 BM25 + opt vectors, parent-child), Scratchpad |
| <img src="docs/assets/readme/slot-skills.svg" width="44" height="44" alt="Open book"><br>`skills/` | scan + inject `SKILL.md` |
| <img src="docs/assets/readme/slot-sdk.svg" width="44" height="44" alt="Magnifying glass"><br>`sdk/` | codebase scanner, `ingestion.py` (2-tier doc→memory), onboarding wizard |
| <img src="docs/assets/readme/slot-mcp.svg" width="44" height="44" alt="Plug"><br>`mcp/` | stdio server, JSON-RPC 2.0, `CognitiveToolsDispatcher` (budgeted egress) |
| <img src="docs/assets/readme/slot-cli.svg" width="44" height="44" alt="Terminal"><br>`cli/` | doctor, install, init, scan, mcp, plan, critic, reflect, memory, skill, session, metrics |
| <img src="docs/assets/readme/slot-flow.svg" width="44" height="44" alt="Bridge"><br>`flow.py` | FLOW_SKILL task-engine bridge |

Beside them: `observe/` (agent-top and its event hook), `grephook/` (names the enclosing functions after a grep), `storage/` (SQLite).

## FLOW_SKILL

MCP tools: `flow_task_submit` / `flow_task_status`, `flow_plan_create` / `flow_plan_approve` / `flow_plan_status`.
`flow_plan_approve` = human gate. Sub-agents run in parallel only after approval.

## The team

<p align="center">
<img src="docs/assets/readme/team-board.svg" width="648" alt="A quest board with six notes: Dr. Eggbot, Chief of Staff, Engineering Lead, Researcher, Builder, Independent Reviewer.">
</p>

`agent-top` can start a conversation with a team of six roles. Each role has one job and a limit. Dr. Eggbot goes first: he prepares every job.

| Role | Job | Limit |
|---|---|---|
| **Dr. Eggbot** | Prepares each job before its role gets it; repairs prompts | Adds to the brief, never replaces it |
| **Chief of Staff** | Settles the goal and hands out the work | Told not to write code |
| **Engineering Lead** | Cuts the work into tasks, each with a check | Has no tool to write files |
| **Researcher** | Finds facts and reproduces bugs | Cannot write to the project |
| **Builder** | Writes the code to the spec | Told to stay in the given files |
| **Independent Reviewer** | Tests the result and shows proof | Cannot write to the project |

The table is for roles on Claude. Codex and OpenCode have other limits: see [Roles on platforms](#roles-on-platforms).

## agent-top (terminal dashboard)


One window, the AGENT HUB, shows the agents that are live on this computer. You can open a session, talk to it, answer its questions and start new ones. It needs a terminal of at least 60x14 characters.

```bash
agent-top          # open the hub
agent-top --once   # print what is live as plain text and exit
```

Without the installed command: `python3.14 -m agent_system.observe.top` (Python 3.11 and later work on Linux). Options: `--cwd DIR` is the folder of new conversations, `--model claude=haiku` their model, `--no-bell` turns the [alert](#first-steps) sound off.

### First steps

1. **Start something.** Type a task and press Enter. The input box names the platform that gets it.
2. **Open a session.** Choose a row with Up and Down and press Enter, or click it. What you type there goes to that session only.
3. **Go back.** Press Left in the empty input. The session keeps running.
4. **Answer a request.** A row that says `needs you` waits for you. Open it and choose *Deny* or *Allow once* with the arrows and Enter.
5. **Leave.** Press Ctrl+C twice in the list. This ends the conversations started here; background sessions of claude keep running.

The list shows only what is live. `/history` also lists what is over, and hides it again.

**Alerts.** The terminal bell rings, and the status line says why, when an agent or session needs you, finishes (also: ends its turn) or fails. Once for each, sub-agents included, and not for what was there when agent-top started. Sessions of other accounts do not ring. `agent-top --no-bell` turns the bell off; the line stays.

### Supervisor

A Supervisor is a Claude session without tools that you discuss a goal with. It writes a brief; you approve it; the Chief of Staff of the project does the work. Open one with `/supervisor`.

- **One per project folder**, each with its own row, state and brief.
- **You approve once, before anything starts.** The brief says what the agents may do with secrets, push and publish, deleting data, outside services and production, and how large the team is. What the goal does not need is forbidden.
- **Inside that brief the roles work on their own:** the Chief of Staff hands out the next task without asking and reports back to the Supervisor. The permission requests of the CLIs still come to you.
- A brief that arrives while the Chief of Staff works waits until it is idle.

Telegram approval, briefs from an external Supervisor (Linux only), setup and what this does **not** protect against: [docs/SUPERVISOR_LINK.md](docs/SUPERVISOR_LINK.md).

### Messages to a sub-agent

A message you type to a sub-agent goes to it word for word, or you are told that it did not. Claude and OpenCode relay it through the parent agent (the header says `(relay)`); Codex sends it directly when the thread accepts input. For a relay through Claude, the sub-agent's panel and the status line report what went wrong:

| Report | Meaning |
|---|---|
| `NOT DELIVERED` | nothing arrived: auto mode blocked the call, it failed, or Claude ended without sending it |
| `CHANGED ON THE WAY` | another or a changed text was sent; the panel shows it |
| `NOT CONFIRMED` | a call was not answered; it may have arrived |

agent-top sends nothing again by itself.

### Folder notes

The searches (Glob, Grep, Read) of the Claude sessions that agent-top starts, and of their sub-agents, come with short notes on the folders found: purpose, start files, imports and commit.

- `agent-system memory map --root X` writes them from the files in git. **Excerpts of tracked files are sent to Anthropic** in one Haiku call: about $0.004 a run for a medium project, nothing when the commit is the same.
- agent-top runs it by itself for each git project with a Claude conversation, after the first message and then every 10 minutes (longer apart after a failure). There is no switch to turn this off.
- The purpose line is a guess of a small model and is marked `~`. The notes are no instructions.
- They are kept in the global memory store; before the first write it is copied once to `agent_system.before-librarian.db`.
- An agent gets each note once (again after a compaction). No notes come with Bash or the [locked shell](#roles-on-platforms), to a Supervisor, or on another platform.

### Keys

They mean the same as in Claude Code. Press `?` in the empty input to see them.

| Key | Action |
|---|---|
| Enter | send the text; with an empty input open the conversation of the marked row |
| Up, Down | choose a row; with a text: its lines, then what you sent before |
| Left | from a session back to the list; from the list to the roles, then Up to the platforms |
| Right | open the conversation of the row; from the roles back to the list |
| Esc | close a list; interrupt the running turn of the session on the screen; twice: clear the text |
| Ctrl+C | interrupt the turn or clear the text; a second press within 2 seconds goes back to the list, and from the list quits |
| Alt+P | model and effort of the conversation or role on the screen |
| Ctrl+R, Ctrl+X | on a Supervisor: rename; stop its turn, a second press closes it |
| `/`, `@`, `?` | commands; files, sub-agents and platforms; the shortcuts |
| Tab | take what is marked in a list, without running it |
| Ctrl+J, or `\` then Enter | new line (on Windows also Ctrl+Enter) |
| Ctrl+O, Ctrl+T | show all tool output; show or hide the progress block |
| Ctrl+] | Linux: from a CLI inside the window back to agent-top. On Windows that CLI takes the whole terminal: leave it with its own command (`/exit` in Claude Code) |
| PgUp, PgDn, Home, End, wheel | scroll. Hold Shift while you drag to select text |

Editing the line: Ctrl+A and Ctrl+E go to its start and end, Ctrl+U, Ctrl+K and Ctrl+W cut, Ctrl+Y pastes, Ctrl+L redraws. Ctrl+P and Ctrl+N are Up and Down. Ctrl+D deletes the next character; with an empty input it leaves like Ctrl+C, but interrupts nothing.

**Keys of the hub.** What you type is always text. Press Esc with an empty input for action mode: the input turns amber, the footer names the keys, and the next key acts. Any other key leaves action mode and does what it always does, so a letter is typed. A second Esc leaves it and does what Esc did before (closes the view, so Esc Esc goes back). Where Esc already has something to do (close a list or question, interrupt a turn, clear a text, leave a panel) it does that first. Action mode exists outside a session while no request, list, question or editor is open; pasted text never acts. Capital or small is the same.

| Esc, then | Where | Action |
|---|---|---|
| 0 | a role's chat, Kanban, the other tabs, the pool | back to the list of all roles |
| 1, 2 or D | chat of a role | Chat; Diff |
| E | chat of a role | edit the role's prompt |
| R | chat of a role | send your last message there again (asks first); to a new session if the role is on a PIP and its rules or model changed |
| X | chat of a role | start the role in a new conversation (asks first) |
| Y | chat of a role, a marked `needs you` card | merge the pull request shown below, after two questions; only when it is ready |
| N | chat of a role, a marked `needs you` card | PIP, see below |

**To one role:** `@eggbot`, `@cos`, `@lead`, `@researcher`, `@builder` or `@qa`, then the text. It goes to the newest conversation of that role that takes text, `@builder#2` to number 2; without a number and without a conversation, one is started.

### Commands

| Command | Action |
|---|---|
| `/start` | new conversation: platform, model, folder, playbook; or switch to an open one |
| `/stop` | stop the marked row, or what is on the screen. It asks before it stops a background session of claude |
| `/open` | open the CLI itself on this session, from a sub-agent on its main conversation (Windows: it takes this terminal). A conversation started here must not be running; a background session of claude may |
| `/supervisor` | a [Supervisor](#supervisor): `new [NAME]`, its name, `close`, `help` |
| `/team` | the roles, with their platforms, models and prompts |
| `/pool` | the results of all roles, and whether the Chief of Staff has them |
| `/steps` | in a session: its steps, or its text |
| `/flow`, `/changes`, `/trace`, `/kanban` | the four tabs: agents, changed files, work of the reviewers, board |
| `/platforms` | look for platforms again, and choose one |
| `/history` | also list what is over, or only what is live |
| `/parents` | sort the list by parent or by role |
| `/cd DIR` | folder of new conversations |
| `/exit` | from a session back to the list, from the list quit |

The `/` list also has the commands and skills of the CLI. If both have the same name, the CLI's is meant, and the one of agent-top is `/hub-NAME`.

### Roles on platforms

Each role of [the team](#the-team) can run on Claude, Codex or OpenCode. Choose a role with Left and Enter, then a platform and a model. The Chief of Staff always runs on Claude. This is what holds a role in a team run:

| Role | Claude | Codex (sandbox) | OpenCode (rules, no sandbox) |
|---|---|---|---|
| Dr. Eggbot, Engineering Lead | no edit tools, no shell | cannot write files | cannot edit, no commands |
| Researcher, Independent Reviewer | no edit tools; a locked shell that writes only a temp folder | cannot write files; runs commands | cannot edit, no commands |
| Builder | edits and runs commands; asks as Claude is set up | writes in the work folder and `/tmp`, runs commands unasked | edits in the work folder, no commands |

- Before a Codex or OpenCode Builder starts, Claude asks you. The request says what does not hold it.

**The locked shell.** On Claude the Researcher and the Reviewer have no Bash. Their shell is a tool of agent-top in one [bubblewrap](https://github.com/containers/bubblewrap) box that lives as long as the role. **It is Linux only and needs `bubblewrap`** (`sudo apt install bubblewrap`). Without it, where the system refuses it, and on Windows, the two roles get no shell at all, only Read, Grep and Glob, and agent-top says so.

| In the box | |
|---|---|
| Write | only a temporary folder under `/var/tmp`; the project and git are read-only |
| Home folder | empty, except its entries without a leading dot (not `snap`, which holds browser logins), a few tool folders and the work folder, so keys and logins are not there; of `.claude/jobs` only the `tmp` folders that exist when the box starts |
| `.env`, `.mcp.json` of the project | hidden, from a worktree also those of the main checkout, also by a second path of a bind mount. If one is replaced while the role runs, its shell stops until the role is started again. A check that needs them is reported as not done. Grep of the two roles leaves out every file of these two names |
| Closed | Docker, sudo, private git remotes, the login of `gh`. Commits are not signed. Variables whose names look like secrets are removed |
| Output | a command that writes more than 100 MiB is stopped |

- Your `Bash(...)` deny and ask rules and your Bash hooks judge each command of this shell too (read from the managed, user and project settings; not those of plugins).
  - A hook of yours with matcher `*` or none gets the tool's own name, `mcp__agent-top-box__shell`: one that looks for the name `Bash` lets its commands pass.
  - A hook of yours that rewrites the input of Grep can undo the exclusion of the two files.
- A resumed session is known by the names of its sub-agents only: if your own agent is called like a role of the team, such as `reviewer` or `builder`, resuming that session in agent-top gives it the definitions of the team.
- **What stays open:**
  - Services on localhost (a database, n8n, adb) can be reached, as with Bash, and one that writes files or runs commands on request is a way to the project.
  - Network access also means that whatever the role can read it can send out. Secrets in other places (a token in a remote address, another file of the project) are not hidden.

**Other platforms**

- A job on Codex or OpenCode takes one brief. You can read its session, but not write to it.
- START opens a session that has one role itself. There a role on Codex or OpenCode can do more, because your yes to a request goes past these limits.

**A git worktree for the Builder.** Off by default: then all roles work in the same folder, and builders that work at the same time can overwrite each other. `own git worktree` in the BINDING of the Builder switches it on for the next conversation. Each of its jobs then gets a new folder in `.claude/worktrees/` of the repository and a new branch.

- It starts from the last commit. What you have not committed, and ignored files such as `.env` or `node_modules`, are not there.
- agent-top never merges, and never removes a worktree that it made. The result of the job names the folder and the branch. `git worktree list` shows all of them.
- To take the work over, commit what is open in that folder, then `git merge BRANCH` in yours. After that, `git worktree remove FOLDER` and `git branch -d BRANCH`: without force, git refuses both while work would be lost.
- Builders on Codex and OpenCode usually leave their work uncommitted: the Codex sandbox does not write git's own files, and OpenCode has no commands.
- For the sub-agents of the Chief of Staff on Claude, Claude Code makes the worktree and removes it by itself if the job changed nothing.
- In a folder without git or without a commit, the Builder works in the folder itself, and agent-top says so. If git cannot make the worktree, the job does not start.
- Git shows `.claude/worktrees/` as untracked unless your `.gitignore` has it.

### Known limits

- **Codex Builder:** it can write some agent settings in its work folder (`.claude`, `.mcp.json`, `.opencode`, `opencode.json`). The next agent there may run what they say, so look at the diff first.
- **OpenCode Builder:** it can write through a link that leads out of the work folder. A formatter, plugin or hook of the project may run code that it edits.
- **Stopping:** when a Codex sub-agent is stopped, its parent keeps running until you stop it too. In OpenCode only the parent can be stopped, with all of its work. Denying a permission in OpenCode ends the turn.
- **Sessions in another terminal:** you can read them, but not write to them while they run there. Type `/bg` there first.
- **Windows:** a platform's own CLI takes the whole terminal until it ends.
- Playbooks run on Claude only.

### More details

<details>
<summary><b>What is on the screen</b></summary>

- **Top bar:** `⚡ AGENT HUB`, then:
  - the repository and branch of the folder;
  - what the Chief of Staff, the Engineering Lead, the Builder and QA are doing (`○` idle, `◐` running, `◈` needs you, `✓` done, `✖` failed);
  - how many agents need you and how many sessions are your turn;
  - tasks done of all, cost, and time of the selected session.

  What is not known shows `—`. A narrow window drops the branch first, then the time, the tasks, the repository, the cost and your turn.
- **Left, platforms and roles.** PLATFORMS is what this PC has, looked up in the background: a filled dot can be used, a hollow one cannot, and the reason stands there when it is selected. Selecting one of the TEAM ROLES shows the chat of that role in the middle; Esc Esc in the list shows all again. Text typed there goes to the conversation on the screen, named above the input with its number (`@Builder#1`); a session that only another terminal can write to refuses it and the text stays. `@builder#2 text` names a conversation, `@builder text` takes the newest one.
- **The chat of a role** has two views. `[1] Chat`: the conversation, the start of the first change, and below it PROOF (changed files and the checks of the pull request; lint, types and dependencies are not measured and show `—`). `[2] Diff`: what is not committed in its folder.
- **PIP (`N`).** Press Esc, then `N`. Dr. Eggbot asks, with Cancel chosen.
  - *Add a guardrail rule* opens the role's hard constraints for you to type it. *Escalate the model* (Claude only: haiku to sonnet to opus; nothing above opus) saves it in BINDING.
  - Neither changes the session that runs, and nothing is run again by itself. Esc then `X` starts a new session with them.
  - So does Esc then `R` while the role shows `PIP`, if its rules or model differ from those the session started with: it asks first, sends your last message there and deletes nothing; if no session starts, the message stays in the box. A session that does not tell what it started with (one of another terminal) gets the message as before.
  - The role shows `PIP` in the list until you close agent-top. There is no option to enforce a static check: a role's settings hold text rules only.
- **Right, BINDING** of the selected role: platform, model, rules, prompt and what its tools allow. See *Team* below.
- **Middle, four tabs.** `Flow`: the agents. `Diff/Term`: the CLI that is open for the selected agent, else what is not committed in its folder, or the changes of the pull request. `QA Trace`: the reviewers' jobs, and of the selected one the result and the commands it ran with the end of their output. In the changes and in QA Trace known secret patterns are masked, which is best effort only; a CLI shows what it prints. `Kanban` shows the agents of Flow in the columns waiting, running, needs you and done.
- **Moving with the arrows** while the input is empty: Left goes from the list to the roles, Up from there to the platforms, Right from the roles to BINDING, Esc back to the list. Up from the first row goes to the tabs, Left and Right change them, Down goes back in. Down from the last row goes to the gate box, if there is one, then to `tasks`. The panel with the keys has a cyan frame. Esc goes back to the list.
- **Flow lists what is live:** agents that run, sessions that need you, every conversation started here, and background sessions of claude whose process is alive, also when they are idle. The lead of a listed agent is listed too. An idle session in another terminal is not. The marked row stays until you mark another one. The last line counts the rest (`282 older: /history`); `/history` lists it, and hides it again. Events of sessions that are over are read only then, so agent-top starts with the background sessions at once and fills in what they do a moment later.
- **The agent board** in Flow, by role: Dr. Eggbot, Chief of Staff (leads), Engineering Lead (planners), Researcher (searchers, debuggers), Engineer / Builder (coders, docs), Independent Reviewer (testers, reviewers), other. With room to spare a line names the tier. Under each role stand the sessions by title, then their agents with model, progress and age; a second line says what the agent does now, its result, or `needs you`. What needs you comes first, then roles with running agents. Old agents fold into `+ N old` (Enter shows them). `/parents` shows the same agents nested under their parent instead.
- **When the list is too long** every job gets one line (what it does now follows its title), a session with one job shares its line with it, and `▼ 6 running, 9 more` counts what is hidden. A helper's result folds into `+ N old` after 10 minutes even if nobody opened it; a failed one stays until it is opened.
- **Needs you** also covers Claude sessions in other terminals: agent-top reads the word `waiting` (a permission prompt, a question) from the CLI's own list in `~/.claude/sessions`, once a second, own account only, and never answers for them. It shows this only when it can check that the session's process is still running.
- **Your turn** counts sessions that ended their turn and that you have not opened since. Codex and OpenCode in other terminals keep no list of waiting sessions, so they never show `needs you`. After Esc in the other terminal the CLI sends no event, so its last action stays until the next prompt. An agent's own description of a shell command is shown as the agent wrote it.
- **A session** fills the window: one line names it, its platform and its state, below stand the conversation and one input box. Text that is half typed stays with its session. A permission request is shown inside the session it belongs to; in Flow its row says `needs you`. `/steps` switches to the steps view (tool calls as steps).
- **Bottom, the input box.** It names who gets the text: `new claude conversation` in Flow, the role in the chat of a role (what you type goes there, as with `@role`), `@name` in a session.
- **Below 120 columns** BINDING is shown when Right or Enter on a role or `/team` leads to it, **below 90** one panel at a time. Where the locale is not UTF-8 all signs are ASCII.

</details>

<details>
<summary><b>Status bar, background tasks and progress</b></summary>

- **The status bar** (windows of 20 rows or more) is about the session on the screen, in Flow the selected one: `ctx` used, reasoning `effort`, `5h` and `7d` usage windows of the account, permission `mode` (shown, never changed here), background `tasks`. `-` is not known, `~` may be out of date (the session has no process here, or the usage was reported more than 10 minutes ago) or uses a context size from agent-top's own table. `5h` and `7d` are current for every Claude session: while the hub is open, a short `claude` process without a model call asks for them soon after the start and then every 5 minutes. Codex is asked while its usage is shown; its 24h window stands there when the plan has no 5h one. `effort` appears after the first or second answer of a claude session started here. Codex reports no tasks, OpenCode only context and mode, sessions of other terminals no tasks. A narrow window drops token counts, reset times, `7d`, `effort`, `tasks`, in that order.
- **Background tasks:** Down, when it has nothing left to do in the list or the history, goes to `tasks`; Enter opens them (what, state, how long, last output), Esc closes the list, then leaves the item.
- **Progress** is never estimated. Each agent's own line has a bar in the same column: `[####----]  57% 4/7` counts finished items only, of a playbook, a plan or the agent's own task list, and says 100% only once the agent is done. Without such a list the bar has no number and slides (`[  ==    ]`) while the agent is active. After a minute without activity it stands still and says `silent`, later `quiet`; needs you, failed and stopped have their own fill and word. claude processes started here get `CLAUDE_CODE_ENABLE_TODO_TOOLS=1`, because newer models keep no task list without it; your settings are not changed. A lead's PROGRESS counts the sub-agents of its current request. With such an agent or a lead selected, a PROGRESS block above the conversation lists the steps, tasks or direct sub-agents; in a low window it is one line.

</details>

<details>
<summary><b>Permission requests and merging</b></summary>

- **Permission requests** show the whole input in the gate box, wrapped and scrolled with PgUp/PgDn, with the CLI's reason when one is given. Below it stand *Deny*, which is chosen first, and *Allow once*: arrows and Enter. Allow counts only after every line of the request was on the screen, for at least 0.5 s. Pasted text, a held key, keys that come together and an Enter for a text you were typing never answer it. Typing sets the choice back to Deny. While there is text in the box the arrows are for the text: Ctrl+U takes it away, and Up brings it back after the request. No bypass or permission-mode flag is ever passed, and the allow reply carries no rule, so no rule is saved. A question from the CLI takes a number or your own text, then Enter.
- **The gate box** below the tab appears only for a real event. A permission request goes first. Else, if the selected session's branch has an open pull request whose checks have all finished, it shows the number and the counts. Down from the last row leads to its rows: *Preview the changes*, *Send back* (puts a message for the builder into the input box) and *Merge*. Merge asks twice, each time with No chosen, about exactly the commit shown; only then it runs `gh pr merge --match-head-commit`. A question that is open for more than 20 seconds, or whose pull request changes, ends as No. Nothing is ever merged or approved by itself.

</details>

<details>
<summary><b>Platforms, conversations and sessions from elsewhere</b></summary>

- **Platforms.** Enter on Claude Code, Codex, OpenCode, Antigravity or Cursor Agent runs that CLI itself in the whole window, in the folder of new conversations, with no flags that change permissions. Questions it asks at the start (login, folder trust, updates) are yours to answer there. One CLI is open at a time. On Linux Ctrl+] goes back and `/stop` on its row ends it; if it fails, its last lines stay in the conversation. To write to a new conversation instead, type `@codex` (or claude, opencode) in the text box and take it with Enter. Antigravity, Cursor Agent and Ollama take no messages from the text box. Ollama opens `ollama run` with the newest model (`/load NAME` there takes another) when its server on 127.0.0.1:11434 answers; agent-top never starts that server. On Windows the CLI takes the whole terminal until it ends.
- **The picker of `/start`.** The *new conversation* tab asks for platform, model, folder and playbook. A platform that cannot run is listed with its reason (`unavailable: ...`, or `checking` while it is probed). Model empty means the CLI default; Left/Right pick from the list or type a name. Folder defaults to the current one. Playbook (claude only) is picked with Left/Right. Enter chooses; the next message opens the conversation, and the choice is kept for that platform. Up from the first field goes to its two tabs, Left and Right change them: *switch to* lists the open conversations.
- **Conversations started here** run as one persistent CLI process each (`claude -p` with stream-json, `codex app-server`, opencode over JSON-RPC). A message sent while Claude works goes out at once: Claude reads it when the running tool ends, or right after the text it is writing. Until then the last line says `sent`; Esc takes it back. Slash commands, and all messages for Codex and OpenCode, wait for the end of the turn (`queued`). Sub-agents are nested and shown with their full text. The process gets `AGENT_EVENTS_DIR` set to the null device, so the observe hook does not spool it. Glob of Claude there leaves out what git ignores, unless you set `CLAUDE_CODE_GLOB_NO_IGNORE`.
- **[Messages to a sub-agent](#messages-to-a-sub-agent).** If Claude calls again in the same turn and it arrives, the panel says so. Commands that act on the conversation (`/plan`, `/model`, `/diff`, `/rename`, `/effort`, `/btw`, `/help`) are not relayed: agent-top says that they are for the main conversation. `/status`, `/resume`, `/hooks` and `/open` open the main conversation, and say so.
- **A session that cannot take text** says why in the input box and what you can do, for example that it runs in another terminal. The text is never sent anywhere else.
- **A background session of claude**, running or stopped, opens in the conversation view like every other: you read its transcript and write to it there. agent-top types the message into the session's own prompt, on a screen it does not show (`claude attach`), and presses Enter only when that prompt was empty, shows exactly your text and no turn runs. A stopped session is woken by it, under the same id. While a turn or a sub-agent runs, the message is `queued` in agent-top; Esc takes it back, and it is lost if you quit. What was not delivered comes back into the input with the reason.
  - Nothing is sent while the session waits for your answer to a permission request or a question: the input says so, and `/open` shows it. Nor when another text already stands in its prompt, or for a message that starts with `/`, `!` or `&`, which are commands of claude.
  - On Windows, which has no pty in the stdlib, you can read it, but only its own screen (`/open`) takes text.
- **Agents started elsewhere** appear from their events. When selected, their text is read from transcripts under `~/.claude/projects` (`%USERPROFILE%` on Windows), own account only: read-only, links on the way and files with a second hard link are refused, nothing is written. Agents of other accounts show events only. Input works only by resuming a session that has ended and runs in no other process; the next message resumes it.
- **Enter on an agent from elsewhere** leads into its session, for a sub-agent into that of its lead. Any that ended is resumed by the message you type. The screen of the CLI opens only with `/open`: a background session then takes the whole window (`claude attach`), Ctrl+] leaves it, and it keeps running until `/stop`. Inside, Ctrl+C belongs to claude: it interrupts the turn, twice in an idle session leaves it.
- **Where the data comes from:** on Linux the observe spools (`~/.local/state/agent-events`, `/var/lib/agent-events/*`, `/var/lib/agent-bridge/events/*`), the flow_engine logs and the agent-bridge ledgers. Sources that cannot be read are shown as `unavailable`.
- **Other agents in `--once` and in n8n:** metadata only (event type, tool name, Agent `description`, ids, cwd).
- **Stale:** the agent's session ended or restarted without it, or it sent nothing for 30 minutes and has no live child. Its next
  event turns it back to running.
- The mouse wheel is captured, so hold **Shift** while dragging to select and copy text.

</details>

<details>
<summary><b>Commands of the CLIs, skills and <code>@</code></b></summary>

- **Slash commands and skills.** `/` opens a completion list (Enter runs what is marked if its name starts with what was typed, else it completes it as Tab does) with the CLI's own commands and skills and those of agent-top, marked `hub:`. Run as control requests with no turn, for this session only: `/plan [off]`, `/effort low|medium|high|xhigh|max`, `/model NAME`, `/btw QUESTION`, `/diff`, `/rename TITLE`, `/help`. Commands that only claude's own window has (`/resume`, `/hooks`, `/permissions`, `/memory`, `/status`, `/login` and others) are marked `claude opens here`: Enter runs the real `claude` on that session and command in the whole window, and `/exit` comes back with the conversation read again. What it writes only changes that pane: clipboard, title and other sequences for the terminal are dropped. Windows has no pty in the stdlib: there claude takes the whole terminal until `/exit`, and the mark says so. A running conversation must end or be stopped first. Without a conversation a new one starts in the chosen folder. A name the CLI does not list is not sent. Other commands and skills go to the CLI as text.
- **`@` completion.** `@` at the start of a word lists the sub-agents of the session and the files and folders below the conversation's folder, without those git ignores. Claude puts the content of `@path` into the message; Codex and OpenCode do not, so there the plain path is inserted and the agent opens the file itself.

</details>

<details>
<summary><b>Playbooks and team settings</b></summary>

- **Playbooks** (claude only). A playbook makes the conversation a lead that briefs sub-agents by role and runs the steps in order; the lead does not edit files itself. Playbooks: `investigation`, `bug-fix`, `feature`, `refactoring`, `perf-issue`, `hillclimb`, `forensics`, `prototype`, `plan`. Roles and models: searcher (haiku), planner (opus), debugger (opus), coder (sonnet), tester (sonnet), reviewer (opus), docs (haiku). A playbook grants no permission.
- **Team.** Six roles in three tiers: Dr. Eggbot, Chief of Staff, Engineering Lead; Researcher, Engineer / Builder; Independent Reviewer.
  - BINDING (`/team`, or Right or Enter on a role) shows the selected one. Every change is saved at once.
  - Enter on a platform binds the role to Claude, Codex or OpenCode; one that cannot run it says why. The Chief of Staff always leads from Claude.
  - Enter on a model takes it. Typing searches the models: only those with all the typed words stay, the first is marked, Enter takes it, Esc clears the search.
  - Enter on RULES or PROMPT opens the editor (Up and Down also lead from one to the other, an empty prompt goes back to the built-in one, Esc saves).
  - Its last rows switch the role on or off, take the recommended models for all, and start a conversation with the team; Up from its first row leads to them.
  - START, the first entry, opens a session that has the role itself; type its task there. Playbook `team` in the picker of `/start` starts a team too.
  - **The pool** (`/pool`) keeps what each role was given, who did it, its state and its result, for each work folder in `~/.config/agent-top/pool/` (`%APPDATA%\agent-top\pool\` on Windows).
    - A job that the Chief of Staff hands out returns to it by itself.
    - A role that you start alone is reported to it when it ends, if it is idle in the same folder, and it goes on without you: at most 5 times until you write to it, and not after Esc.
    - A role sees only its order: agent-top adds no result of another role to it, on any platform. What a role needs from another one, the Chief of Staff (or you) puts into its brief.
  - **A team run** applies from the next conversation started. The Chief of Staff is that conversation and its model is the session's; the other active roles are its sub-agents, or on another platform jobs of that CLI.
    - A job on another platform takes one brief only: its session can be read, not written to.
    - For such a job that may write files Claude asks you first, also in mode auto; the request says which CLI, which model and what does not hold it.
    - The Chief of Staff hands out the Engineering Lead's tasks itself, because a sub-agent that may start agents could start one that edits files.
  - **Dr. Eggbot goes first.** While he is on, every prompt for a sub-agent in a Claude session of agent-top passes through him before the sub-agent gets it: jobs of the team on every platform, of the playbooks and of a conversation without either, follow-ups to a sub-agent (`SendMessage`), and a message that starts a turn of a role you started alone.
    - He works from the request alone. The role gets it word for word, and below it what he wrote. agent-top does this with a hook of Claude, so it does not depend on the model.
    - He has a row directly before the job he prepares (`step 1/2 prepare`), and an entry in `/pool`.
    - He gets 180 s and at most $0.50 for one job; each job costs that much more. Switch him off in BINDING to do without.
    - If he fails, his row says why, and the role and the Chief of Staff are told; the role works with the request as it was.
    - **Not prepared:** a message you type to a sub-agent and that agent-top asks the main agent to relay (your words and nothing else reach it; agent-top marks the relay with a file in `~/.config/agent-top/relays/`, a hash of session, recipient and text, used once, not accepted after a day); your message into a turn that already runs; Claude sessions not started or resumed in agent-top (unless you add the hook below); agents of a workflow script; sub-agents that Codex or OpenCode start themselves.
  - **For every Claude session of this account**, also outside of agent-top: the command `/usr/bin/python3.11 -I -c 'import sys, json; sys.path.insert(0, sys.argv[1]); from agent_system.observe._wteam import egg_hook; print(json.dumps(egg_hook("all"), indent=2))' <this checkout>` prints two hooks (`PreToolUse`, `SubagentStop`) to add to `hooks` in `~/.claude/settings.json`. They take Dr. Eggbot from BINDING. Sessions of agent-top have the same hooks already and do not run them twice.
  - **Sessions without a team are in the pool too.** The result of each sub-agent is kept there, masked; `/pool` shows it. No prompt is told of it.
  - Only the Builder has Edit and Write. The Researcher and the Reviewer have a shell, and a shell can write files too: there only the prompt forbids it, and the normal permission requests stay. The Chief of Staff has all tools of the session.
  - Codex jobs of a team run in its sandbox, without your Codex configuration, rules, plugins and ChatGPT connectors, so your own "forbidden" rules do not count there either; by Codex's documentation those in `/etc/codex/requirements.toml` still do (not tried). The sandbox protects `.git`, `.codex` and `.agents` at the top of the work folder, but a Codex Builder can write `.claude`, `.mcp.json`, `.opencode` and `opencode.json`, which the next Claude or OpenCode there runs: look at the diff first.
  - OpenCode has no sandbox, only rules. A Builder there cannot edit `.git` or the settings of Claude, Codex and OpenCode by their names (other capitals are another name, except on Windows), but it does follow links that lead out of the folder, and project code that it edits can be run by a formatter, plugin or hook you have already.
  - When a job on another platform ends, whatever it started and left running is ended too. More than 1 MB of answer ends it.
  - A Claude session with a role from START that you go on with after agent-top was closed gets the tools and the model of that role again, and keeps the prompt it was started with. If BINDING has it on another platform by then, or `team.json` is not valid, it goes on without those limits; the line above it says so before you send.
  - Saved in `$XDG_CONFIG_HOME/agent-top/team.json` (`~/.config`, on Windows `%APPDATA%`), mode 600: one object, role -> `{"model", "active", "prompt", "constraints"}`, and for the Builder `"worktree": true` if that is on. A file that is not valid is left as it is and the defaults are used, with a line that says why; saving then moves it to `team.json.bad` (or the next free name). Nothing is saved or started if the file changed since it was read (`/team` reads it again), and nothing is saved if it is a link.

</details>

### Install the event hook

agent-top sees other Claude Code sessions through this hook. `install.sh` and `agent-system install --target hooks` set it up for you.

<details>
<summary><b>Install by hand, what it records, and how to turn it off</b></summary>

`agent-top` sees other Claude Code sessions through the events that `agent_system/observe/hook.py` writes. Merge the
entries below into your Claude Code `settings.json` and keep the hooks you already have. Replace `<python>` with a
Python 3.14 interpreter and `<repo>` with the absolute path of this checkout (forward slashes also work on Windows).

```json
{
  "hooks": {
    "SessionStart": [{ "hooks": [{ "type": "command", "command": "\"<python>\" -s -P \"<repo>/agent_system/observe/hook.py\"", "async": true, "timeout": 10 }] }],
    "UserPromptSubmit": [{ "hooks": [{ "type": "command", "command": "\"<python>\" -s -P \"<repo>/agent_system/observe/hook.py\"", "async": true, "timeout": 10 }] }],
    "PreToolUse": [{ "hooks": [{ "type": "command", "command": "\"<python>\" -s -P \"<repo>/agent_system/observe/hook.py\"", "async": true, "timeout": 10 }] }],
    "PostToolUse": [{ "hooks": [{ "type": "command", "command": "\"<python>\" -s -P \"<repo>/agent_system/observe/hook.py\"", "async": true, "timeout": 10 }] }],
    "PostToolUseFailure": [{ "hooks": [{ "type": "command", "command": "\"<python>\" -s -P \"<repo>/agent_system/observe/hook.py\"", "async": true, "timeout": 10 }] }],
    "SubagentStart": [{ "hooks": [{ "type": "command", "command": "\"<python>\" -s -P \"<repo>/agent_system/observe/hook.py\"", "async": true, "timeout": 10 }] }],
    "SubagentStop": [{ "hooks": [{ "type": "command", "command": "\"<python>\" -s -P \"<repo>/agent_system/observe/hook.py\"", "async": true, "timeout": 10 }] }],
    "Stop": [{ "hooks": [{ "type": "command", "command": "\"<python>\" -s -P \"<repo>/agent_system/observe/hook.py\"", "async": true, "timeout": 10 }] }],
    "SessionEnd": [{ "hooks": [{ "type": "command", "command": "\"<python>\" -s -P \"<repo>/agent_system/observe/hook.py\"", "async": true, "timeout": 10 }] }]
  }
}
```

To run a copy from another folder, keep `hook.py` and `redact.py` side by side (plus `_win.py` on Windows).

**What it records:** one JSON line per event with time, host, uid and user name (the SID and `USERNAME` on Windows),
session, agent, tool and prompt ids, event and tool name, agent type, model, cwd and transcript path. `input` holds the
prompt or the tool input; `output` holds the tool response, the error, or the last assistant message. Metadata covers
`Agent` calls (description, subagent type, background flag, first 200 characters of the prompt, child id, status,
model), session source or end reason, and tool duration. **So prompts and tool text are on disk.** Known secret patterns
are masked first, which is best effort only. `input` and `output` are cut at 2 048 bytes each and a whole event at
8 192 bytes. The hook opens no network connection, prints nothing and always exits 0.

**Where:** `events-YYYYMMDD.jsonl` in `AGENT_EVENTS_DIR` if set. Otherwise `%LOCALAPPDATA%\agent-system\events` on
Windows; elsewhere `/var/lib/agent-bridge/events/<user>` if writable, else `~/.local/state/agent-events`. A day file
stops growing after it passes 50 MiB. When a new day file starts, your files older than 3 days are removed, then your
oldest ones while the folder exceeds 50 MiB.

**Disable:** remove these entries from `settings.json`. To keep them but write nothing, set `AGENT_EVENTS_DIR` to the
null device (`/dev/null`, or `NUL` on Windows) in the environment Claude Code runs in. Neither removes files already
written; delete the spool folder for that.

</details>

<img src="docs/assets/readme/seasons.svg" width="100%" alt="Trees in spring, summer, autumn and winter">

## Windows notes

- `agent-system memory review` is unsupported: it prints `error: memory review is unsupported on Windows` and exits 3.
  `--approve` and `--approve-all` are refused too (exit 4 `APPROVAL_REQUIRED` without a human terminal, else 3).
- The observe hook and `agent-top` run on Windows (`windows-curses` is installed with the package there). The [locked shell](#roles-on-platforms)
  and the intake of external briefs do not. Posting to n8n does not either: the forwarder cannot read the webhook secret, so only `--dry-run` works.
- Use absolute Windows paths for `AGENT_SYSTEM_DB_DIR` (e.g. `D:\tmp\db`) to avoid POSIX path issues in Git Bash.

## Test

```bash
pip install -e ".[test]"
pytest -q                  # Python 3.14; CI runs it on Linux and Windows
```

## Static gate

Run the shared authoring/CI gate after activating the environment:

```bash
python scripts/check_static.py
python scripts/check_static.py --root agent_system --imports --exports
```

The gate runs Ruff, strict mypy, `compileall`, then a standard-library AST
check for local imports, cycles, declared dependencies, and literal package
exports. Dynamic imports and computed exports are reported as unverified.
Enable the repository hook explicitly with `git config core.hooksPath .githooks`;
first record any existing value with `git config --get core.hooksPath`. It
refuses partial staging or unstaged tracked edits before running the gate.
Restore the recorded value, or unset it only when there was no prior hook path.

## Docs

- [QUICKSTART.md](QUICKSTART.md) — install + usage (verified commands)
- [docs/README.md](docs/README.md) — index of all documents: architecture, API, database, roles and rights, decisions
- [CAPABILITY_MAP.md](CAPABILITY_MAP.md) — 7-module map + specs

<sub>Look inspired by cosy farming games. All pixel art here is original.</sub>
