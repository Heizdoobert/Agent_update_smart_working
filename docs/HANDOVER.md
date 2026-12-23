# Handover

State on 2026-12-24. For the person or agent who goes on with this repository.
The [README](../README.md) says how to use it, the [changelog](../CHANGELOG.md) lists every change.

## What is finished

Merged pull requests:

| PR | What it brought |
|---|---|
| #42 | Progress per agent, and the real CLI inside the window |
| #43 | The team screen: six roles with model, prompt and constraints |
| #44 | The agent board fits its height and says who needs you |
| #45 | The AGENT HUB: all of agent-top in one window |
| #46 | An Enter typed before the CLI check is over is sent afterwards |
| #47 | A message reaches Claude while it works |
| #48 | Enter opens a platform's own CLI inside the hub |
| #49 | Status bar and list of background tasks |
| #50 | Enter opens a running background session of Claude |
| #51 | Every session has its own screen |
| #52 | Enter leads into sessions that ended or never reported their end |
| #54 | The hub uses the keys of Claude Code |
| #56 | Current 5h and 7d account usage in the status bar |
| #53 | Roles of the team on Codex and OpenCode; only live sessions at the start, the rest with `/history` (#55) |
| #62 | The test suite passes on Windows CI; setup files are written with LF line endings |
| #58 | Windows Terminal keeps the background after `/open` |
| #59 | UTF-8 output to a pipe on Windows |
| #60 | Team roles on Codex under Windows keep the user's sandbox setting |
| #61 | Tokens per row and colours by depth in Flow (Windows) |
| #63 | One pool of role results, Dr. Eggbot first, BINDING with Right |

## Architecture of the hub

All files are in `agent_system/observe/`, standard library only (plus `windows-curses` on Windows).

- **Events in:** `hook.py` writes one masked line per Claude Code event (`redact.py`). `roster.py` turns events into rows. `top.py` reads the event folders and is the entry point.
- **Window:** `_wintop.py` holds the state, keys and commands. `_whub.py` draws the hub, the tabs and the gate box. `_winboard.py` draws the board and the conversation, `_wbar.py` the status bar.
- **Conversations:** `_winlive.py` keeps one CLI process per conversation. The drivers are `_wclaude.py`, `_wcodex.py` and `_wopencode.py`.
- **Real CLI in the window:** `_wpane.py`, on a pty, so not on Windows.
- **Sessions from elsewhere:** `_wtrans.py` reads their transcripts and never writes.
- **Usage:** `_wusage.py` asks the CLIs in the background.
- **Team:** `_wteam.py` has the roles and their limits. `_wteamrun.py` is the MCP server that gives a role to Codex or OpenCode. `_whold.py` ends what such a job leaves running (Linux).
- **Playbooks:** `_wplaybook.py`.

The rest of the system is in [ARCHITECTURE.md](ARCHITECTURE.md).

## Install, update, go back

- **Install:** the command in the [README](../README.md#install). Linux, no sudo.
- **Look first:** `./install.sh --check` changes nothing.
- **Update:** run `./install.sh` again. It takes only a clean checkout on `main` and moves it forward to `origin/main`.
- **Go back:** the package runs from the checkout, so switch it to an older commit and start `agent-top` again:

  ```bash
  git log --oneline -20
  git switch --detach <commit>
  ```

  If the dependencies changed in between, install the package again from that checkout. `git switch main` returns to the newest state. `install.sh` refuses to run on a detached commit.
- **Settings:** `install.sh` keeps the originals of changed user files in `~/.local/state/agent-system/backup-*`. Copy a file back from there.
- **On `main`:** undo a merged pull request with a revert pull request. Never force-push.

## Test

```bash
pip install -e ".[test,symbols]"
pytest tests/observe -q          # the hub
pytest -q                        # everything, takes long
python scripts/check_static.py   # Ruff, mypy, imports
python -B -m pytest -q deploy/trust_boundary/tests   # Linux only
```

CI runs on Linux, macOS and Windows. For a change of the screen, also open the hub at 160x45 and 80x24.

## Known limits

- **Windows CI:** passes. The 2000-item indexing limit is 300s there, 120s elsewhere. Console resize tests skip sizes larger than the runner's desktop.
- **Codex Builder:** it can write some agent settings inside its work folder: `.claude`, `.mcp.json`, `.opencode` and `opencode.json`. Look at the diff before another agent starts there.
- **OpenCode Builder:** there is no sandbox. It can write through an existing link that leads out of the work folder.
- **OpenCode models:** no real model was tested, only the real CLI with a scripted local one.
- **Usage:** it relies on parts of the Claude CLI that are not documented. If they change, the bar shows `~` or `-`.
- More limits for users are in the [README](../README.md#known-limits).

## Open work

1. **PR #15** (security remediation): large, old, aimed at the branch `dev`, and in conflict. Decide what is still needed and split it.
2. **PR #32** (softer wording of the instructions that the installer writes): a draft, to review.
3. **B3 memory install:** the code is merged (#29), the install on the host is postponed. Pin the current commit first, then run `deploy/trust_boundary/b3/b3_setup.sh`, which is a dry run by default. `b3_undo.sh` takes it back.
4. **Agents under their own account:** agents still run as the user. The accounts and rules are prepared in `deploy/trust_boundary/`; moving the daily work there is not done.
5. **Not reproduced:** pink zones in `agent-top`. Ask for a screenshot and the terminal's name.

## What only a person can do

- **Approve plans:** `flow_plan_approve` is the human gate. An agent never calls it for itself.
- **Log in to the CLIs** (Claude, Codex, OpenCode and others), and answer their first questions about trust.
- **Merge at the QA gate:** the hub shows the checks and asks twice. Nothing is merged by itself.
- **Answer permission requests**, also the one before a Builder on Codex or OpenCode starts.
- **Run what needs root,** such as the B3 install, and approve proposed memory in a terminal.
