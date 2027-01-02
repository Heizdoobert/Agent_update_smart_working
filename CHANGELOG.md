# Changelog

All notable changes to the `agent-system` framework will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/), and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

---

## [Unreleased]

### Fixed
- agent-top: runs without hooks (the Supervisor, Dr. Eggbot and other one-run roles, the usage meter, `memory map`) no longer fail with "Connection refused" when `ANTHROPIC_BASE_URL` points to a proxy on this computer that only a hook starts; they go to `https://api.anthropic.com`, unless the login is a key or a cloud provider.

### Security
- agent-top, locked shell of Researcher and Reviewer: closed gaps in what it hides. Grep with a `~` path, `~/snap`, `.env` and `.mcp.json` of the main checkout seen from a worktree or by a bind mount's second path, Read in `$TMPDIR` by another spelling, the guard on a non-UTF-8 code page, the rest of `.claude/jobs`, and Grep over the project no longer show keys. Hooks with `if` run only when their rule matches, output is limited to 100 MiB, a cancelled call ends its command, and more secret variables are removed.

### Changed
- agent-top: on Claude the Researcher and the Reviewer have no Bash any more. Their shell runs in a bubblewrap box: project and git are read-only, only a temporary folder can be written, keys and logins are hidden, and your `Bash(...)` rules and hooks still apply. **On Linux this needs `bubblewrap`**; without it, and on Windows, the two roles have no shell at all (see README, also for what stays open).
- agent-top, Flow: Right, Enter and a click on a row always open its conversation inside the hub, also for a background session of claude, running or stopped. What you type there is delivered to that session, and the answer appears in the conversation. The screen of a CLI opens only with `/open` or from PLATFORMS. A message for a session with a running turn is queued (Esc takes it back); while the session waits for your answer nothing is sent. On Windows such a session can be read there, but only its own screen (`/open`) takes text.
- agent-top: Ctrl+] in the screen of a background session leaves it for good, instead of keeping a second view of it open.

### Added
- agent-top: short folder notes come with the searches of the agents of its Claude sessions. `agent-system memory map` writes them from the files in git, with one Haiku call when the project changed; agent-top runs it for every git project with a conversation, after the first message and then every 10 minutes. The notes are purpose guesses, marked as such, and are kept in the global memory store (backed up once before the first write). The expected gain is small.
- `install.sh` installs the `symbols` extra (tree-sitter) and downloads its grammars, so the grep symbol hook also covers ts, js, go and cs on a fresh machine. If that fails, for example offline, the install goes on and says so.
- agent-top: Dr. Eggbot prepares every prompt for a sub-agent in a Claude session of agent-top, also in playbooks, in a conversation without a team, and follow-ups to a sub-agent. Each one costs one more run (at most 180 s and $0.50); switch him off in BINDING.
- agent-top: the results of sub-agents of Claude sessions without a team are kept in the pool too. With two hooks in the settings of Claude (see README) this and Dr. Eggbot hold for every Claude session, also outside of agent-top.
- agent-top, BINDING: typing searches the models of the platform. The first one found is marked, Enter takes it, Esc clears the search.
- `agent-top` rings the terminal bell and shows a short status line when an agent or session needs you, finishes or fails, once per event and not for what was there at the start. `--no-bell` turns the bell off.
- agent-top on Windows, Flow: each row shows the tokens in the context of its agent, where known, and the titles of sub-agents are coloured by depth.
- agent-top: `own git worktree` in the BINDING of the Builder (off by default) gives each of its jobs a new git worktree and branch, so that builders do not overwrite each other. Its result names both; agent-top never merges or removes them.
### Fixed
- agent-top: a message that you type to a sub-agent of Claude goes to it word for word: Dr. Eggbot no longer adds to the call that relays it (auto mode could block the changed call). The sub-agent's panel and the status line say what became of it if it did not go as typed: `NOT DELIVERED` (nothing arrived), `CHANGED ON THE WAY` (another text arrived) or `NOT CONFIRMED` (not known), and what you can do.
- agent-top: the Supervisor that wrote a brief now gets the final report of the Chief of Staff by itself (also: failed, stopped), so it can discuss the result with you; you no longer paste it. A message to the Supervisor carries one line for each brief that is not over, and the `SUPERVISOR` area and `/pool` say whether it has the report.
- LLM patcher: the time limit now also ends what `claude` started. On Windows a `claude.cmd` wrapper no longer keeps the call waiting past the limit; on Linux no process is left running behind it.
- agent-top: the reviewer and the review skills ask for one kind of verdict (pass, findings, failed) and, where CI runs the whole suite, only for the tests of the change.
- agent-top: a sub-agent outside agent-top that hands its report over with `SubagentHandback` and writes nothing after it now has that report as its result in the pool.
- MCP: a result cut to its byte budget keeps its small fields, also those after an oversize one.
- MCP: the error text of a failed tool is masked for secrets and cut to 2000 characters.
- MCP: `agent_context_prepare` over budget keeps every memory and matched skill and shares the room between them and between the text fields of each, cutting and marking only the longest texts and the echoed goal, instead of answering only `_omitted`. A result within the budget is not cut.
- MCP: `agent_reflect` with code too large for its result says that the artifact was left out and whether it differs from the input, instead of dropping it under `_omitted`.
- agent-top: Dr. Eggbot on Claude gave no answer, and every job went on without him, where `verbose` is on in the settings of Claude.
- `agent-top` in Windows Terminal: after `/open` (or a CLI of PLATFORMS) gave the screen back, the top rows kept the terminal's own background until the window was resized.
- Windows: `agent-system`, `python -m agent_system.memory.approved` and the forwarder dry run write UTF-8 to a pipe. Before, Vietnamese text ended them with `UnicodeEncodeError`.
- Windows: the setup wizard, `agent_plugin.json` and merged client configs are written with LF line endings; a config that already uses CRLF keeps it.

### Docs
- README: new layout with original pixel art, a short agent-top guide with one table of keys and one of commands, and folded reference parts. Links to files that do not exist are gone.
- `docs/HANDOVER.md`: state of the work, how to install, update, go back and test, known limits and open work.
- `graphify-out/` is ignored by git.

### Added
- **Windows support:** the observe hook, forwarder (`--dry-run` only), chat, `agent-top` and the grephook run natively, and the spend ledger lock works there. `windows-curses>=2.4.2` is a new dependency on Windows only.
- **`agent-top`, the AGENT HUB:** one window on Linux and Windows that shows the live agents of this computer and lets you talk to them (Claude, Codex, OpenCode). No bypass flags are passed to the agents.
    - **Layout:** platforms and team roles on the left, the list or the open session in the middle, the settings of a role (BINDING, Right from the roles) on the right, the input box at the bottom. Four tabs: Flow, Diff/Term, QA Trace, Kanban.
    - **Keys are those of Claude Code:** Enter, Esc, the arrows, `/`, `@` and `?`. Ctrl+C interrupts or clears, a second press leaves. All else is a command: `/start`, `/stop`, `/open`, `/team`, `/steps`, `/flow`, `/changes`, `/trace`, `/kanban`, `/platforms`, `/history`, `/parents`, `/cd`, `/exit`.
    - **Live sessions only:** Flow and `--once` show what is live. `/history` also lists what is over, and only then reads its events.
    - **One session, one screen:** Enter or a click opens a session with an input that talks only to it. One that cannot take text says why.
    - **Messages to a working Claude** go out at once and are read after the running tool or text. Esc takes back what was not read yet. Codex, OpenCode and slash commands wait for the end of the turn.
    - **Permission requests and merges** are lists where Deny and No are chosen first. A merge needs two answers, and `gh` refuses it if the head has moved.
    - **Status bar:** context, effort, usage windows, permission mode and background tasks. The 5h and 7d usage is current for every Claude session, refreshed every 5 minutes without a model call; Codex is asked while its usage is shown.
    - **Progress** comes from playbook steps and the agents' own task lists, and is never estimated.
    - **Platforms:** Enter opens the CLI of Claude Code, Codex, OpenCode, Antigravity, Cursor Agent or Ollama inside the window (on Windows in the whole terminal). `@codex` starts a conversation by message.
    - **Team:** six roles with model, on/off, prompt and hard constraints, saved in `~/.config/agent-top/team.json`. Each role except the Chief of Staff can run on Claude, Codex or OpenCode. A role that writes files on another platform asks before it starts.
    - **Pool of the roles:** what each role was given, who did it, its state and its result are kept in one pool for each work folder (`~/.config/agent-top/pool/`, for this account only, secrets masked, sizes bounded). `/pool` shows it, and whether the Chief of Staff has each result. A role that is started alone and ends, well or not, is reported to the idle Chief of Staff of that folder, which goes on by itself; before, its result reached nobody. At most 5 turns begin like that without a message from you, and Esc stops them until you write again. A role sees only its order: agent-top adds no result of another role to a job, a brief or a message, and Dr. Eggbot prepares a job from the order alone.
    - **Dr. Eggbot goes first:** every job for a role of the team passes through him before the role gets it, on every platform. The request stays word for word and he adds to it. For the Chief of Staff a `PreToolUse` hook of Claude enforces it, and permission requests stay as they were. This costs one more run for each job (at most 180 s and $0.50); switch him off in BINDING. His row stands directly before the job he prepares, with step, model and state; jobs named after him no longer count as Builder or "other", and the line at the top shows him.
    - The roles of the team and of the playbooks are told to finish a job and to report evidence, and the leads to hand out the next task while work remains.
    - In the view of a sub-agent, `/plan`, `/model`, `/diff`, `/rename`, `/effort`, `/btw` and `/help` are no longer sent to its lead as text: a line says that they are for the main conversation. Commands that open the CLI itself (`/status`, `/resume`, `/hooks`, `/open`) say that it is the main conversation.
    - **Playbooks** (Claude only) run the steps of a kind of work with a sub-agent for each.
    - **Transcripts** are read for the own account only; on Linux links, foreign owners and files with a second hard link are refused.
- **Memory screen gate and agent-writable inbox (F-7, GAP-10):** agents can now propose memory without writing to `agent_system.db`.
    - `agent_system/memory/learn_gate.py`: `screen(s, what)` refuses empty text, text over 4096 UTF-8 bytes, invisible or control characters (TAB, LF and CR are allowed; the hidden ranges and the categories Cc, Cf, Cs, Co, Cn, Zl, Zp are checked by `invisible(c)`) and instruction-like or delimiter patterns. It raises `LearnRejected` (a `ValueError`) as `"<what>: <reason>"` and never quotes the input (r8 6.1a1, E-1, D-17).
    - `human_tty()` is a convenience check only, not a control against a uid-1000 model: a pty plus `env -u CLAUDECODE` passes it (R-B2W, closed by H-17). `read_tty(prompt)` reads one line (max 256 bytes) from `/dev/tty`, never stdin, and opens it binary and unbuffered because text mode `r+` fails on a tty (E-B3-1).
    - `agent_system/memory/inbox.py`: `inbox_add(text, source, db, *, kind, key)` screens every field before the database file is created (a refusal writes nothing), then does `INSERT OR IGNORE` into `inbox` in `/var/lib/agent-bridge/memory/inbox/inbox.db` (journal mode DELETE, file mode 0644) and returns the row sha256 (`row_sha`). It raises only `LearnRejected` or `OSError`, so the B3-T5 MCP tool `inbox_add` can call it as uid `agent`. `inbox_import(path, db)` reads JSONL and lists each skipped line as `line N: reason`. `APPROVED_DB` and `APPROVED_DDL` define the approved store.
    - CLI: `agent-system memory inbox-add --text T --source S [--db P]` and `memory inbox-import --file F [--db P]` (exit 1 if any line was skipped). Both run before any `SemanticMemory()` or `SQLiteStore()` is built, so they never create `agent_system.db`.
- **Human review of proposed memory:** `agent-system memory review [--show SHA] [--approve SHA] [--approve-all] [--inbox P] [--approved P]`.
    - It copies the inbox (`O_NOFOLLOW`), recomputes and screens every row, and lists rows as `OK` or `REJECTED <reason>`. A rejected row cannot be approved. Exit codes: 0 ok, 2 usage, 3 refused, 4 no human terminal.
    - Approval needs a human terminal and is bound to the sha256 values on screen: the inbox is copied again after the prompt, and nothing is approved if a displayed row changed. `--approve-all` prints every approvable row in full (key, source and whole text) before the prompt; only the plain list cuts the text at 80 characters. An inbox over 16 MiB, or one that is a view or has generated columns, is refused. `approved.db` is replaced atomically with mode 0444.
- **B3 memory trust boundary:** the `agent-memory` MCP server (`agent_system/memory/mcp_server.py`, stdlib only) gives uid `agent` two tools, `inbox_add` and `approved_search`. The latter opens `approved.db` read-only with a new connection per call (`agent_system/memory/approved.py`).
    - `deploy/trust_boundary/b3/b3_setup.sh` and `b3_undo.sh` install and remove the server, its `managed-mcp.json` entry (after a human reads the diff) and the probes. Both default to a dry run. The entry sets `PYTHONSAFEPATH=1`, so a workspace cannot shadow the server modules.
    - Probes: `run.sh` gains phases `b2`, `b3` and `b4`; `p09.sh` also checks create, rename and remove in the approved directory; `b3_seed.sh` and `b3_visible.sh` are new.
- **Agent observability in local n8n (#18):** every Claude Code session, subagent and nested child appears in an n8n roster, so all agent activity can be checked in one local GUI. Nothing runs until it is installed on the host; this release only adds the code and deploy files.
    - `agent_system/observe/hook.py`: Claude Code hook that appends one redacted JSON line per event to a per-uid spool. It never opens a network connection, so it works for uids that the nft fence keeps off localhost, and the webhook secret never reaches the hook or the spool.
    - `agent_system/observe/redact.py`: secret masking with bounded patterns, applied before truncation.
    - `agent_system/observe/roster.py`: derives the parent/child tree. `SubagentStart` carries no parent id, so a new subagent is first linked provisionally, and only when exactly one pending spawn of the same type exists in that session. The definitive link comes from the parent's `PostToolUse(Agent).tool_response.agentId`, which also corrects a wrong provisional guess.
    - `agent_system/observe/forwarder.py`: tails the spools and the FLOW_SKILL and Close_workflow `flow_engine.log` files, then POSTs batches to the n8n webhook. Resends are idempotent; spool files written by other uids are treated as hostile input. Flags: `--once`, `--dry-run`, `--spool`, `--flow-log`.
    - `deploy/observe/`: docker-compose for n8n bound to `127.0.0.1:5678` only, the "Agent events ingest" workflow (tables `agent_events` and `agent_roster`), `n8n_setup.py` (creates tables, publishes the workflow, `--rotate-secret`, `--query-roster N`) and the systemd `--user` unit `agent-events-forwarder.service`.
    - `source_tool` field on events and roster rows. Allowed values are `claude-code`, `codex` and `opencode`; on Claude hook events a missing value means `claude-code` and anything else is stored as `unknown`; flow-log rows carry none. Adapters set it with `hook.py --source-tool`. Codex and OpenCode adapters are not shipped yet.
- **Live n8n views for agent activity:** two more workflows, created and updated by `deploy/observe/n8n_setup.py`, and a setting on ingest.
    - "Agent roster page" (`deploy/observe/n8n/agent_roster_page.workflow.json`): `GET http://127.0.0.1:5678/webhook/agents` returns one self-contained HTML page (no script, no external resource) that refreshes every 3 s. It shows the `agent_roster` tree built from `parent_id` (sessions, subagents, nested children, flowexec plans and steps, flow_engine tasks) with tool, model tier, a status badge, start time and last-seen or duration, then the last 50 `agent_events`. Every value is HTML-escaped. The webhook uses n8n's built-in HTTP Basic auth (credential `agent-roster-page`, user `viewer`). `n8n_setup.py` generates the password once into `~/.config/agent-events/roster_page_password` (mode 600) and reuses it on later runs; it is never printed or put in a workflow. Show it locally with `cat ~/.config/agent-events/roster_page_password`. The port stays bound to `127.0.0.1`, but processes with host networking could otherwise read the page.
    - "Agent ledger pipeline" (`agent_ledger_pipeline.workflow.json`): a sub-workflow whose Switch routes each flowexec ledger event (forwarder events `plan` and `plan_step`) to one node of plan submitted, grant, step started, step done, step failed, pushed, plan closed, so the Executions tab shows which stage fired. Ingest feeds it with a fire-and-forget Execute Workflow call guarded by an IF on `pool == flowexec`; both nodes use `onError: continueRegularOutput`, so a pipeline failure never affects ingest. The sub-workflow is created but not published (it has no trigger to activate).
    - Ingest now sets `saveDataSuccessExecution: all`, so every event shows up live in the Executions tab. The roster page does not save successful runs (it fires every 3 s).
    - Re-run `n8n_setup.py` to install; table ids, the ingest webhook path and the secret handling are unchanged.
- **Live B2/B3 pipeline in n8n:** the forwarder now also tails every `/var/lib/agent-bridge/reports/*/ledger.jsonl` (new plan dirs are picked up as they appear) and watches the file names in `plans/` and `grants/`. Plans and steps become roster rows with pool `flowexec` and `source_tool` `flowexec`: plan status `submitted`, `granted`, `running`, `done` or `failed`; one step row per job (a failed step shows its `FAILED_*` code in `last_action`). Grant files are never opened, only their names are used. Nothing is shown when the directory is unreadable. Flag `--bridge` (env `AGENT_BRIDGE_DIR`, `''` disables).
- **Trust boundary B1 network fence (#16):** an nft table `inet agent_bridge` (output hook) for the sandbox uids `agent` and `flowexec`, installed by `deploy/trust_boundary/b1/b1_setup.sh`.
    - `agent`: TCP to any local address is rejected with a reset. UDP is rejected except DNS to `127.0.0.53:53`. DNS over TCP is not available to `agent`; this is an accepted limitation.
    - `flowexec`: TCP and UDP to any local address are rejected, except DNS to `127.0.0.53:53` over both protocols (DEC-3).
    - Local UDP is now rejected as well as TCP (F1).
- **Trust boundary B2 accepted on the host (code in Close_workflow #27, #28, #29):** the B2 exit gate passed on 2026-12-21. The `flowexec` runner (`flow_engine/flowexec/`), the `agent-bridge` CLI and `plan_submit` tool (`flow_engine/agentbridge/`) and `deploy/b2/` live in the Close_workflow repo and are not in this repository. This repository's part is the B1 setup that B2 runs on (the uids, staging repos, nft fence and policy files above) and the probes P21 and P22.
    - Host acceptance, run by the user: UA-14 ran two demo plans end to end to `DONE` (a parallel plan, then an integration plan that reads its reports), with a verified ledger, three staging branches and a human fetch and merge. UA-15 ran probes P1..P22 with 0 FAIL. The B2-X exit gate passed 21 checks.
    - Item 6 of the gate (listener inventory diff) passed only through a user-approved exception for the local n8n listener on `127.0.0.1:5678`; nft rejects it for `agent` and `flowexec`.
    - Where to read how the two repos connect: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md), section 8.4.

### Changed
- **Also on Linux: more secrets are masked and secret files are not recorded.** The observe hook keeps the event of a tool call that touches a secrets file but records no input or output. A command that only contains a token such as `x.key` or `id_foo` loses them too.
- **Also on Linux: grephook latency is lower** (lazy `__version__` and imports, cheap grep prefilter), and files without a symbol backend no longer count against the deadline or file limit, so it can report symbols that were cut off before.
- **Recovery recipes and parent traces are per checkout.** A new table `checkout_recipes` sits next to `recovery_recipes`, which stays as the untagged fallback: a lookup reads the checkout's own recipe first, then the untagged one. Parent traces follow the same rule and never come from another checkout. Older installs keep working on the same database, but they do not see rows in `checkout_recipes`.
- `memory recipe-record` and `memory recipe-get` gained `--root` (default: the current directory) to pick the checkout.
- **`agent_spawn_guard` allows `run_in_background` (#16, DEC-4):** background spawns of the lookup agents (`lookup-haiku`, `lookup-sonnet`) are no longer denied. Other subagent types and `isolation` are still refused.
- **Probe P13 covers the full B1 fence (#16):** it now also checks local UDP and IPv6 `::1` rejects for both uids, that the `127.0.0.53` DNS stub still answers, and, as `flowexec`, that an unlisted local TCP port is rejected while `127.0.0.53:53` stays reachable.

### Fixed
- Team roles on Codex under Windows: the user's own `[windows] sandbox` (`elevated` or `unelevated`, no other key) is passed to `codex exec`, which otherwise rejected every command and ran read-only. A job with a narrower sandbox than asked for, or with every command rejected, is now a failure (`isError`) with the reason.
- Windows: the spend ledger lock uses `msvcrt` instead of an unconditional `fcntl` import, and `memory review` says it is unsupported instead of raising `AttributeError`.
- **A crashing critic no longer fails `CriticEngine`:** it adds a `CRITIC_CRASHED` error diagnostic, scores 0 for that critic, and the aggregate result is REJECT. The other critics still run.
- **Probe P13 accepts EPERM for rejected local UDP (#16):** when nft rejects locally generated UDP in the output hook, the kernel fails the send with EPERM (Python `PermissionError`), not `ECONNREFUSED`. P13 now accepts both for UDP. TCP still requires a refused connection, and a silently dropped packet still fails.
- **Probe P8 (#16):** accepts a backgrounded `lookup-haiku` spawn in the positive case, checks denied calls against the guard policy, retries once when the model made no policy-breaking call, and keeps the output stream when it fails.
- **Two bugs found only on the real host, fixed in Close_workflow (#28, #29):** the unit tests were green and did not catch either. `agent-bridge approve` crashed because `/dev/tty` was opened in text read-write mode, which an unseekable tty refuses (#28, now binary mode). Pushing to the root-owned staging repo failed with "dubious ownership" because the receive-pack child had no `safe.directory` (#29). The host copies were patched by hand with the same two one-file changes before the PRs merged.

### Verified
- **n8n live observability (2026-12-22):** the live check LC-2 passed 13 of 13 checks. An agent tree of main, child and grandchild appears in the roster with 0.7 to 2 s lag; the `flow-task` row, the ingest execution and the ledger pipeline are present; the roster page answers 401 without auth and renders with auth. The daily 03:00 delete is removed from the published ingest workflow, so history is kept forever.
- **grephook stdlib system install** is verified for the uid of the user and for `agent`.
- **grephook tree-sitter add-on** is installed and works for the uid of the user (latency median 29.9 ms with no grep, 43.6 ms on a tree-sitter hit). The `agent` uid is pending the bwrap fix below.

### Security
- `agent-top`: a request can be allowed only once every line of it was drawn. Events that other accounts may write (deep JSON, odd ids and dates, very long parent chains) no longer end it.
- **Masking fix:** `password = value` and `setx NAME Bearer value` left the value readable since #33.
- **Secret masking** in the observe hook covers more formats. Masking and secret-file detection are pattern based, so best effort only.
- On Windows, newly created spool folders are private to the current user and SYSTEM; existing folders keep their permissions. File ownership is checked by SID and reparse points are refused. **DACLs are not checked.**

### Known issues
- Windows: POSTing to n8n, `memory review` and direct `ctypes` grammar loading are not supported, and the spend ledger lock waits with no timeout.
- `agent-top`: playbooks are Claude only, and Codex and OpenCode have limits on stopping sub-agents.
- `agent-top`: a Codex Builder can write some agent settings inside its work folder, and an OpenCode Builder can write through a link that leads out of it. OpenCode was tested with a scripted local model only.
- **Windows CI is red on `main`:** 66 failed tests and 10 errors in the last finished run on 2026-12-23, mostly older than the hub. Linux and macOS pass.
- Four `deploy/trust_boundary/tests/test_b1_setup.py` checks fail on a host where the B1 fence is already applied, because the dry run then prints `ok:` instead of `would:`.
- **Observability debt** (IDs are from the n8n observability live runbook, `Agent_system_reports/n8n_observability/LIVE_RUNBOOK.md`):
    - OQ-1 and OQ-2 are deferred until after B3. OQ-1: the hook inside a flowexec bwrap worker cannot reach any spool, so worker tool calls, prompts and stdout are not visible; only the plan, step and job lifecycle shows through the ledger (debt G1). OQ-2: re-running `b1_setup.sh` drops the managed observe hook of uid `agent` until it is pasted back, because the hook entry is not in `deploy/trust_boundary/policy/agent/managed-settings.json` (debt G8).
    - G12: observe data grows without bound by design. The n8n tables `agent_events` and `agent_roster` and the stored executions are never pruned, and the roster page reads every roster row on each 3 s refresh. Watch `du -sh ~/.n8n` (review at 1 GB). Only local state is bounded: `roster.prune` drops forwarder-local rows after 14 days and `hook.py` rotates the spool by age and size; neither touches n8n.
    - G16: `deploy/observe/n8n_setup.py` creates the "Agent ledger pipeline" sub-workflow with `publish=False` (around lines 241 and 297). On a fresh install it stays unpublished, and n8n 2.x then refuses to publish "Agent events ingest" because it references the pipeline (HTTP 400). Workaround: publish the pipeline sub-workflow first, then the ingest workflow.
    - G17: `flow-task` failed with Redis NOAUTH since 2026-12-21 (B1 UA-3), because `FLOW_SKILL` read no `REDIS_PASSWORD`. Fixed by Close_workflow PR #32 on `main`, and ported to `feature/orchestrator-route` in commit 8aec942, which waits for the user to fast-forward it.
- **grephook tree-sitter under bwrap:** a non-setuid bwrap maps root-owned files to uid 65534, so `tree_sitter_language_pack` refuses its grammar cache and `.ts`, `.go` and other non-Python spans come back empty in `agent`-uid sessions. The fix is in progress on branch `fix/grephook-ts-bwrap` (commit a01a5e6, not merged).

### Changed (refactor-only, no behavior change)
- **Packaging (C1):** wheel discovery now explicitly includes `agent_system` and all subpackages; guarded by `tests/test_packaging.py`.
- **Single-source version (C2):** `__version__` is read from installed package metadata (`importlib.metadata`, fallback `0.5.0+dev`); `agent_plugin.json` aligned to `0.5.1`.
- **Type safety (C3/C8):** resolved all baseline mypy errors (typed `sqlite3.Cursor` row callbacks, `cast` for Any-returning APIs) and enabled `strict = true` globally in `[tool.mypy]`. `mypy agent_system/` is clean in strict mode.
- **CI (C4):** mypy config centralized in `pyproject.toml`; CI gate runs `mypy agent_system/` under strict config.
- **Layering (C5):** new dependency-free `agent_system/core/budget.py` (`CONTEXT_WARN`/`CONTEXT_CRITICAL`/`context_usage`); `metrics.context_usage_pct` delegates to it and re-exports for public API. `core/session.py` no longer imports `metrics`/`storage` at runtime (lazy `SQLiteStore`).

### Removed
- **Dead code (C6/C7):** dropped unused `MCTSNode.uct_score` (kept public `q_value`); deleted unreferenced `agent_system/feature_flags.py`.

## [0.5.1] - 2026-12-07

### Fixed
- **Rules quality (ingestion + scanner):** preserve `**bold**` markers when synthesizing rules — the bullet-stripping regex ate the first `*`, leaving malformed `*Bold**: ...`; now only real list bullets are stripped. Rule extraction is scoped to root-level docs (AGENTS.md, README.md, CONTRIBUTING.md) so design-doc narrative no longer pollutes `detected_rules` (docs are still indexed for Tier 2). (#8)
- **Adversarial-audit defects (6):** SchemaCritic non-dict JSON no longer false-passes; dropped over-broad `obj.eval()`/`obj.exec()` false-positive in the AST security gate; injective `state_id` so A* no longer prunes valid paths; PurePythonBM25 search preserves `reinforcement_count` + lineage; metrics treat 0 as valid for `context_usage_pct`/`kv_cache_hit_rate`. (#4)
- **Flaky cache test:** v2 payload size now differs from v1 (Windows NTFS coarse mtime resolution). (#7)

### Added
- **Adversarial audit Rounds 16–20:** 82 new tests — deeper unit (ThoughtGraph DAG/cycle/prune/topo, truncator edge cases, MCP JSON-RPC parser, 4-thread concurrency), cross-component integration boundaries, stress (100 concurrent MCP dispatches, 2000-item index), fuzz (seed=42, 630 iterations), subprocess E2E. Result: 0 new defects. Suite: 445 passed, 1 skipped. (#5)
- **Docs:** appendix on `agent_plugin.json` name-field audit in `eval.md`. (#6)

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

## [0.4.5] - 2026-12-05

### Added
- **P1-1: `session_id` declared in `TOOLS_SCHEMA`** — every MCP tool now advertises an optional `session_id` field in its `inputSchema.properties` (never in `required`). Previously the dispatcher read `arguments.get("session_id")` to drive Session Token Accounting but no tool exposed the field, so MCP clients (Claude Desktop, Cursor, …) could never send it. Fully backward-compatible. Test: `test_tools_schema_all_tools_declare_optional_session_id`.
- **P1-2: rank 4+ insight clamp unified to character-based truncation** — `SemanticMemory._finalize_item` (rank > 3 branch) now uses `StructuralTruncator.truncate_chars(max_chars=INSIGHT_MAX_CHARS)` instead of `truncate_text(max_bytes=INSIGHT_MAX_CHARS)`. Previously a 200-*byte* budget cut Vietnamese/UTF-8 insights at ~70–100 chars; now the 200-*char* budget is honoured consistently with `reflector.py`'s `_record_insight`. Test: `test_rank4plus_insight_clamped_by_chars_not_bytes`.
- **Flow-task human gate in MCP** — `flow_task_submit` and `flow_plan_approve` refuse without `confirmed=true` (the agent must ask the user for model + OK first) and pass `--confirm` to the CLI; `flow_task_status`/`flow_plan_create`/`flow_plan_status` unchanged. Pairs with the flow-task `--confirm`/`FLOW_ASK_USER` gate.
- **Flexible flow-task model selection (Close_workflow)** — model defaults no longer hardcoded: `FLOW_CODE_MODEL`, `FLOW_GENERAL_MODEL`, `FLOW_AGY_MODEL`, `FLOW_POLICY=off` (config.toml keys `code_model`/`general_model`/`agy_model`/`policy`/`ask_user`); e.g. `qwen3.8:27B-256K` needs no code change. `flow-task doctor` reports the model settings in effect.
- **Memory context upgrade (256k models) + MCP egress budgets** — `ContextBudget` byte ceilings in `core/truncator.py` (`SCRATCHPAD_STEP_BYTES` 16 KB, `EPISODIC_PARENT_BYTES` 32 KB, `MCP_DEFAULT_BYTES` 16 KB, `MCP_EXPANDED_BYTES` 48 KB, `TOTAL_MEMORY_PROMPT_BYTES` 96 KB). New MCP tool **`agent_context_prepare`** (goal → budgeted `{memories, matched_skills, budget_info}`, best-memory-first ordering); `agent_memory_search` + `agent_plan` gained `detail_level = summary|expanded`; `plan` CLI gained **`--no-memory-priors`**. Parent-Child doc ingestion (`sdk/ingestion.py`) links heading chunks to a `doc_parent:<file>` parent for trace expansion. See `CAPABILITY_MAP.md` (now exists — README link is no longer a dead link).
- **Runtime telemetry + Session Token Accounting (`f271023`)** — `RuntimeTelemetryCollector` (RLock-guarded, 9-metric snapshot: RRF search count/latency, parent-expansion bytes, prior-hit rate, MCP dispatch count, token-budget utilization), `compute_runtime_metrics`, `get_default_telemetry` singleton, thread-safe aggregation. `SessionManager.record_token_usage` is now an **atomic read-modify-write via `BEGIN IMMEDIATE`** (fixes the lost-update race under concurrent MCP dispatch). Dispatch wiring records `record_mcp_dispatch` + per-session token accounting (stderr on failure). `agent-system metrics` surfaces a new **Runtime Telemetry** section. `SemanticMemory.search` and `MemoryPriorEstimator.estimate` accept an injectable collector.
- **`agent_reflect` structured JSON contract (`74985e5`)** — the MCP `agent_reflect` tool now returns `{success, status, score, artifact, message, recipe_recorded}` (was a bare artifact string; now consistent with `agent_critic`/`agent_plan`).
- **Monotonic Score Guard + Auto-Recipe loop + critic rules (`83d8031`)** — the reflector gained a **Monotonic Score Guard** (never regresses a higher score) + an **Auto-Recipe loop** (records a recovery recipe via `task_id`/`issue_key` on a resolved reflection), and the critic gained `BARE_EXCEPT` / `MUTABLE_DEFAULT_ARG` AST rules. `task_id`/`issue_key` threading is now supported end-to-end.
- **Production Hardening — Mục 3 (doctor + MCP wiring + CI gate)** — `agent_system/doctor.py`: Python floor check raised to `>=3.14` (was `>=3.9`); `memory-db` now reports the three **schema-v2 core tables** (`semantic_memories`, `recovery_recipes`, `sessions`) instead of the legacy `memories` table; new **required `schema-v2`** check verifies `semantic_memories` carries `embedding`, `source_task_id`, `source_issue_key`, `reinforcement_count`; new **`priors-smoke`** check runs one 0-LLM `MemoryPriorEstimator.estimate()` pass to prove the prior path does not raise. `MCPServer.__init__` now accepts `session_manager: SessionManager | None` and **self-constructs a `SessionManager` by default**, threading it into `CognitiveToolsDispatcher` so Session Token Accounting is on by default on the production MCP stdio path. CI (`test` job) gains an **`agent-system doctor --json`** hard gate (exits 1 on any required-check failure) on Ubuntu / macOS / Windows. Backward compatible: all original doctor keys retained, output stays JSON-serializable, and the existing 277 tests stay green.
- **`mypy` CI gate (blocking)** — `mypy agent_system/` with baseline flags. Pipeline: lint → mypy → test. ⚠️ **Fixed 2026-12-04:** the gate was actually **red** (4 errors in `memory/semantic.py`); now 0 across 47 source files (see Fixed below).
- Ruff gate extended with **pyupgrade (UP) ruleset** at `target-version = "py314"`.
- **`tests/test_python_floor.py`** — guard: fails with a clear message if the package is imported on Python < 3.14.
- `docs/specs/SPEC-mypy-fix.md`, `PLAN-mypy-fix.md`, `SPEC-python-floor-314.md`, `PLAN-python-floor-314.md`; `features.json` F-008/F-009.
- `agent-system doctor [--json]`: health report (DB, embeddings, MCP clients, flow-task bridge).
- MCP tools `flow_task_submit` / `flow_task_status` / `flow_plan_create` / `flow_plan_approve` / `flow_plan_status` and the `agent_system.flow` bridge to the FLOW_SKILL task engine (plan -> approval -> parallel sub-agents -> evidence report).
- Universal protocol tells agents to pass their own model id and wait for the user's OK before `flow_plan_approve`.
- Optional semantic search: `pip install 'agent-system[embed]'` (fastembed, `memory_vectors` table, BM25 top-up); `AGENT_SYSTEM_DB_DIR`.
- Opt-in LLM patcher for `reflect` (`AGENT_SYSTEM_LLM_PATCH=1`); MCP tool `agent_memory_index`.
> **Note:** `MCPServer` self-constructs a default `SessionManager` (and its `SQLiteStore`) on startup unless one is injected, so running the MCP server creates the local `agent_system.db` on first use. Tests pin `AGENT_SYSTEM_DB_DIR` to a temp dir to avoid touching the real store.

### Changed
- **Python floor: 3.9 → 3.14** (`requires-python >=3.14`, F-009). Codebase modernized: 397 pyupgrade fixes (`list[X]`/`dict[X]`/`X | None`, `enum.StrEnum` for `CriticStatus`). CI now runs lint + mypy + tests on Python 3.14.
  - ⚠️ **Breaking:** Python 3.9–3.13 can no longer install/run this package.

### Fixed
- **`mypy` CI gate was red (2026-12-04)** — `memory/semantic.py` hybrid-RRF loop shadowed the loop variable `item_id` as `MemoryItem` (top-25 ranked lists) then reused it as `str` (ranked_ids); mypy flagged 4 errors (assignment + `dict.get`/index). Renamed the final loop var to `rid`; behavior byte-identical, **mypy now 0 across 47 source files** (verified: ruff ✓, mypy ✓, 221 pytest ✓).
- **Python 3.9 import crash (latent):** `sdk/scanner.py` + `sdk/ingestion.py` used `str | Path` in runtime-evaluated positions without `from __future__ import annotations` — would fail on import for any Python < 3.10. Now annotated via `Union` + future import.
- `core/truncator.py` — variable shadowing in dict-branch truncated (`candidate` → `candidate_dict`); behavior unchanged, mypy-narrowing fixed.
- `cli/main.py` `metrics` dashboard — all entries normalized to `Metric` (no ad-hoc dicts).
- Installer wrote rules files with `write_text`, overwriting the user's own `~/.claude/CLAUDE.md`; it now maintains a marked block only.
- Installer registered the bare command `agent-system`, which GUI clients cannot resolve; it now writes the absolute launcher path.
- MCP recipe tools called methods that do not exist.
- `.venv/` was tracked in git; now ignored.
- **CI flake (Windows runner):** `tests/test_e2e.py` asserted the whole cognitive pipeline finishes in <1000ms of wall-clock — non-deterministic on shared, loaded runners (measured 1607ms on a healthy run; failed CI 2026-11-23 while macOS/ubuntu passed). Replaced with a generous 10s regression ceiling; sub-second remains a soft reference metric.
- **CI flake (Windows runner, storage):** `tests/test_storage.py::test_concurrent_store_init` left a SQLite WAL handle on the temp DB; Windows then refused the `shutil.rmtree` teardown with `WinError 32` (file in use). The `temp_db` fixture now runs `PRAGMA wal_checkpoint(TRUNCATE)` and unlinks the db/wal/shm files with retries before teardown, so the temp dir always cleans up. No-op on Linux/macOS.

### Removed
- `requirements.txt` — **archived** to `Archive/requirements.txt.stale-20261120` (stale: listed fastapi/celery/redis/pydantic that the package does not import; `pyproject.toml` declares zero runtime dependencies and CI installs from it — a stale pin list is a supply-chain + audit surface).

## [0.4.2] - 2026-10-29

### Added
- **Antigravity (AGY CLI) Installer Integration**: Added `agent-system install --target agy` (or `--target antigravity`) to automatically configure `~/.gemini/config/mcp_config.json` and inject universal rules into `~/.gemini/config/rules/AGENTS.md`.

## [0.4.1] - 2026-10-29

### Added
- **Automated Client Installer (`agent_system.sdk.installer`)**: Added `agent-system install [--target {all,claude,cursor,windsurf,mcp,rules}] [--dry-run]` to automatically configure MCP server entries and inject Universal System Instructions across AI agent clients.
- **Inline JSON & Pipeline Flexibility**: Enhanced CLI `_read_input` to parse inline JSON strings directly in `--initial` and `--actions` without intermediate temporary files.
- **Multi-Format Critic Routing**: Auto-detection and routing for Markdown prompt rules (`MarkdownRulesCritic`) and plugin manifests (`PluginManifestCritic`) across CLI `agent-system critic` and MCP tool `agent_critic`.
- **Hierarchical Project Map (`docs/PROJECT_MAP.md`)**: Structured Level 2/3 summary index for selective context loading and subagent isolation.

### Optimized
- **Rules File Synchronization**: Updated Level 1 rules files (`CLAUDE.md`, `GEMINI.md`, `AGENTS.md`) to include `agent_system.mcp` and new CLI commands (`scan`, `mcp`, `install`), strictly bounded at 3,024 bytes (<3KB) with 100/100 `MarkdownRulesCritic` score.

## [0.4.0] - 2026-10-29

### Added
- **Zero-Dependency Model Context Protocol (MCP) Server (`agent_system.mcp`)**:
  - `MCPServer`: Compliant JSON-RPC 2.0 stdio engine adhering to MCP Protocol Version `2024-11-05` using 100% Python standard library (`sys`, `json`, `dataclasses`).
  - `CognitiveToolsDispatcher`: Dispatches 8 core cognitive tools (`agent_plan`, `agent_critic`, `agent_reflect`, `agent_memory_search`, `agent_memory_recipe_record`, `agent_memory_recipe_get`, `agent_scan`, `agent_init_auto`) directly in-memory with sub-second latency ($<5$ms).
  - CLI subcommand: `agent-system mcp [--root PATH]` enabling native plug-and-play tool execution for Claude Desktop, Cursor, Antigravity, and Windsurf.
  - Documented **ADR-006** (`docs/decisions/0006-zero-dependency-mcp-server-protocol.md`) and **SPEC-mcp-server** (`docs/specs/SPEC-mcp-server.md`).
- **End-to-End Bidirectional Stdio MCP Test**: Added `tests/test_mcp_e2e.py` testing subprocess stdio piping and JSON-RPC handshakes.

### Optimized
- **MCP Response Helper Simplification**: Unified JSON-RPC response construction across all server methods via `_json_result` and `_json_error`.
- **Shared Persistent Storage Instance**: Lazily cached `SQLiteStore` instance across memory tool executions in `CognitiveToolsDispatcher`, preventing file descriptor churn.

## [0.3.0] - 2026-10-29

### Added
- **Brownfield Codebase Scanner (`agent_system.sdk.scanner`)**:
  - `CodebaseScanner` and `ProjectManifest` contracts extracting tech stack, test frameworks, build commands, and coding conventions from Python, Node/TS, Rust, Go, and Makefile manifests.
  - Bounded markdown documentation parser with heading extraction and safe I/O (up to 50KB per doc).
- **Dual-Tier Knowledge Ingestion Engine (`agent_system.sdk.ingestion`)**:
  - `KnowledgeIngester` synthesizing Tier 1 rules (`.agent/rules.md` and companion `AGENTS.md`) strictly bounded to $\le 3072$ bytes via `StructuralTruncator` and scoring 100/100 on `MarkdownRulesCritic`.
  - Tier 2 Semantic Memory ingestion chunking documentation by H2 headings (`## `) into SQLite Store for deep on-demand retrieval.
- **CLI Commands for Brownfield Onboarding (`agent_system.cli.main`)**:
  - Added `agent-system scan [--root PATH] [--json]` for machine-readable JSON payloads (consumed by AI Agent CLIs) or human-readable project summaries.
  - Added `agent-system init --auto [--root PATH] [--json]` for non-interactive first-time onboarding of brownfield codebases.
- **ADR-005**: Documented Context Hierarchy and Active Budget Governance (<3KB) in `docs/decisions/0005-context-engineering-hierarchy-and-budget-governance.md`.
- **Context Budget Multi-Plugin Guard**: Added `max_bytes=3072` constraint and automatic `StructuralTruncator` trimming to `PluginRegistry.get_project_rules()`.

### Optimized
- **Rules Context Compression**: Re-engineered project rules (`CLAUDE.md`, `GEMINI.md`, `AGENTS.md`) down to 2824 bytes (strictly under 3KB limit), achieving 100/100 pass score on `MarkdownRulesCritic` with zero diagnostics.
- **Code Simplification & Refactoring**:
  - Unified plugin hook dispatching in `PluginRegistry` via `_dispatch_pipe`, eliminating repetitive try-except loops across event triggers.
  - Extracted `_build_rule_critic_report` in `config_rules.py`, removing duplicate status and suggestion construction between `MarkdownRulesCritic` and `PluginManifestCritic`.
  - Simplified JSON byte calculations in `StructuralTruncator` with dedicated `_json_bytes` helper.
  - Replaced lambda assignments with named functions in `cli/main.py` and `astar.py` (PEP 8 compliance).
  - Streamlined `ActionDefinition.is_applicable` using generator expression with `all()`.
  - Removed unused template imports from `OnboardingWizard` scaffolding.

## [0.2.0] - 2026-10-29

### Added
- **Pluggable SDK Architecture (`agent_system.sdk`)**:
  - `BasePlugin`, `PluginManifest`, and `ProjectContext` contracts for external project extensibility.
  - `PluginRegistry` with safe dynamic module loader using `importlib.util.spec_from_file_location` and strict Path Whitelisting.
  - Multi-plugin support with priority-based conflict resolution and deduplication on Action names.
  - Plugin Hook Event Bus: added `on_before_plan`, `on_after_plan`, and `on_critic_report` hooks to `BasePlugin`.
- **Interactive Project Onboarding Wizard (`agent_system.sdk.wizard`)**:
  - `OnboardingWizard` with safe I/O (`isatty` checks) and automated rollback on `KeyboardInterrupt`/`EOFError`.
  - Scaffolding of `.agent/rules.md`, `agent_plugin.json`, and template `plugin.py`.
  - Added CLI subcommand `agent-system init`.
- **Configuration & Rules Critic Adapters (`agent_system.reflection.adapters.config_rules`)**:
  - `MarkdownRulesCritic` validating top-level headings, even markdown code fences, and context byte budgets.
  - `PluginManifestCritic` validating manifest JSON schema, Python identifiers, SemVer format, and rules path.
- **Top-level CLI Entrypoints**:
  - Added `agent_system/__main__.py` and `agent_system/cli/__main__.py` supporting `python3 -m agent_system` and `python3 -m agent_system.cli`.
- **Architecture Decision Records (ADRs)**:
  - Documented ADR-001 through ADR-004 in `docs/decisions/`.

### Changed
- **Markdown Code Fence Preservation in StructuralTruncator**:
  - Automatically detects odd markdown code fences (` ``` `) when truncating under 3KB and appends a closing fence before `...[TRUNCATED]`.
- **CLI Planning Action Fallback**:
  - Parameter `--actions` in `agent-system plan` is now optional; automatically falls back to actions supplied by the active project plugin.
- **Lazy CLI Import**:
  - Refactored `agent_system/cli/__init__.py` with lazy `__getattr__` to eliminate `runpy` RuntimeWarnings.

### Optimized
- **BM25 Search & Indexing Performance**:
  - Replaced $O(N)$ doc length summing in `PurePythonBM25.add_document` with $O(1)$ accumulator `total_doc_len` (4.18x speedup on 10,000 docs).
  - Implemented targeted term cleanup in document updates (27.70x speedup on 1,000 updates).
- **MCTS UCT Node Selection**:
  - Precomputed parent visit log factor at the parent node level, eliminating redundant `math.log` calls across children.

---

## [0.1.0] - 2026-10-28

### Added
- **Core Cognitive Architecture (`agent_system.core`)**:
  - Data contracts: `TaskGoal`, `Plan`, `ActionStep`, `ThoughtNode`, `CriticReport`, `DiagnosticItem`, `TraceRecord`.
  - `StructuralTruncator` for unicode-safe and JSON-syntactic truncation (<3KB).
  - Cross-process `SessionManager`.
- **Reasoning Engines (`agent_system.reasoning`)**:
  - Directed Acyclic Thought Graph (`ThoughtGraph`) with cycle detection and node fusion.
  - Deterministic $A^*$ Planner (`AStarPlanner`).
  - Stochastic Monte Carlo Tree Search (`MCTSPlanner`).
  - Discrete `StateMachineTransitionModel` and hashable `StateNode`.
- **Reflection & Critic Engine (`agent_system.reflection`)**:
  - Composite `CriticEngine` and `SchemaCritic`.
  - `PythonAstCritic` auditing AST syntax, type annotations, and forbidden calls.
  - `SelfReflector` with bounded loop ($N \le 3$) and oscillation detection.
- **3-Tier Memory & Storage (`agent_system.memory`, `agent_system.storage`)**:
  - `EpisodicMemory` for execution traces and recovery recipes.
  - Hybrid `SemanticMemory` (SQLite FTS5 with pure-Python BM25 fallback).
  - `WorkingScratchpad` with fine-grained per-session locking.
  - Concurrency-hardened `SQLiteStore` (`PRAGMA journal_mode=WAL;` and `busy_timeout=5000;`).
- **Dynamic Skills & Batch Prompt Distillation (`agent_system.skills`, `agent_system.distillation`)**:
  - `SkillRegistry` with filesystem whitelisting and YAML frontmatter parsing.
  - `DistillationEngine` for offline Teacher-Student prompt optimization.
- **Unified CLI (`agent_system.cli`)**:
  - Subcommands: `plan`, `critic`, `reflect`, `memory`, `skill`, `session`.
  - Standard UNIX pipe (`stdin`/`stdout`) support.

