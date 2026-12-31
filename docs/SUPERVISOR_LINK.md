# Supervisor link of agent-top

A Supervisor hands a goal to the Chief of Staff (CoS) of a work folder. There are two kinds: those of agent-top (`/supervisor`, one
for each project folder), and a process under its own uid, outside agent-top, that writes files. **No brief reaches a CoS before the owner approves it on
agent-top.** The intake of files is Linux only (it reads `/proc`). Code: `agent_system/observe/_wsuper.py`.

## Approve and Deny

- A brief waits as a request in the Supervisor session, and its row shows `WAITING_HUMAN_APPROVAL <brief_id>`. The panel and
  the Telegram message name the Supervisor (`Supervisor <name of its project folder>`, or `external Supervisor`), the folder
  and the CoS, say if the id or the same text was sent before, and show the whole text, which is exactly what is sent.
- Only a key press answers it. Deny is chosen; Approve takes an arrow and Enter, after the text was on the screen for 0.5 s and
  was scrolled to its end. A held Enter does not count. Esc, quitting agent-top or an end of the CLI send nothing and deny nothing.
- Deny drops it. A brief file that was denied is written to the ledger and never asked again.
- Approve sends it to the CoS of that folder. With none open one is started in that folder, whatever folder the window is in.
  If the folder is gone, or now is a link that leads elsewhere, nothing is sent, the reason is said and the request stays.
- While a request waits the box takes no text: answer it first, then ask the Supervisor for a change. Only `/model NAME` and
  `/effort LEVEL` go in the chat of a Supervisor. No brief goes to a role other than the CoS.

## While the Chief of Staff works

An approved brief does not enter a running turn by itself. It waits while the CoS runs a turn, has sub-agents at work or waits
for your answer, and is sent once, exactly as approved, when the CoS is idle. Several for one CoS go in the order of approval,
one for each turn, before the results of the pool. With an idle CoS it is sent at once.

- It is shown at its Supervisor: in its chat as `APPROVED, NOT SENT` with why it waits and for how long, `[Send now]` and
  `[Take back]` (click them, or press Enter on an empty line), and on its row as `brief queued` or `brief paused`.
- `Send now` sends it into the running turn. `Take back` sends nothing, leaves a note in the Supervisor session and writes an
  inbox brief to the ledger as denied.
- Esc on the CoS's turn, or a CoS that failed, pauses it: from then on only `Send now` sends it. A paused one holds up no other.
- A click counts only for the brief that was on the screen for 0.5 s, so a double click acts on one brief.
- A brief that was sent and for certain not received (the CoS could not start, or gave it back after Esc) waits again as
  paused, `it was not received`. An inbox brief is asked for again. One whose fate is not known is never sent again.
- A paused brief counts as `NEED YOU` on the top line.
- Its author, id, title and the `unconfirmed` mark are set when it is sent, not when it is approved: a pushback of the running
  turn still belongs to the brief before. Sending needs no second approval, but if the approved CoS is closed, or the folder
  is gone or leads elsewhere, nothing is sent and you are asked to approve again; a changed folder can be approved only once it
  leads there again. A CoS in a worktree of that folder that agent-top made counts as in it. An inbox file that is gone or changed is not
  sent; a newer file with its id withdraws it.
- A newer brief of the same Supervisor does not replace it; the box of the newer one says that it still waits. `/cd` in that
  Supervisor's chat is refused, and closing it asks first.
- It is not saved. Quitting agent-top says so and sends nothing; an inbox file is asked for again after a restart.

## The report back

The Supervisor of agent-top that wrote a brief gets its end by itself, as one message that starts `[agent-top] REPORT` with
`brief_id`, `state` and `brief_title`; you do not paste anything. It tells you what came out, what is open and what you must
decide. The external Supervisor gets no report: it has the outbox, as before.

- A brief is over when the turn of its CoS has ended, none of its sub-agents runs or is still to be answered, nothing is
  queued for it and no request waits for you. Turns that only wait for sub-agents are not sent. After a command in the
  background has ended, the report waits a second for the turn that the CLI may open for it.
- The report is the last answer of the CoS, masked, cut in the middle over 8192 characters, and marked as data of other agents
  that approves nothing. What the CoS said before that answer is added only as far as it fits, also from a turn of its own that
  ran before the report went; if the turns do not fit together, only the last text of each is taken. `START_BRIEF` and
  `PUSHBACK_ALERT` in it are written with a hyphen. A final answer that is a pushback goes as a pushback only.
- A turn that the CLI opens by itself after that (a late note of a sub-agent) is not sent. A new final answer after your own
  message, after new work of a sub-agent or after a command in the background has ended is sent too, marked `(update)`; never
  the same text twice, and at most 5 for a brief without a message of yours to the CoS.
- A CoS that failed, was stopped or was closed is told in one short message with no report.
- Your own message to an idle CoS ends the reports of that brief, so that other work is not reported as the brief.
  Not when a turn in the last report ended with a question (a `?` in its last three lines) or was a pushback, and not
  after a failure or a stop: then your message is part of the brief, so other work that you type right after an Esc is reported
  as the brief. A question without `?` counts as none, and a `?` with a letter or digit right after it is part of a link. Where its pushbacks go is not
  changed by this (see [Pushbacks](#pushbacks)).
- It goes only to the Supervisor that wrote the brief, only when it is open and idle; until then it waits, and it is dropped if
  that one is closed. The `SUPERVISOR` area shows the newest report and `/pool` the reports of the folder: waits, on its way,
  the Supervisor has it. It is not saved: quitting agent-top loses a report that was not sent.
- When you write to the Supervisor while briefs of it are not over, agent-top adds one line for each to your message: waits for
  your approval, approved and not sent, or the CoS at work and with which roles.
- Not covered: a second brief sent into a running turn (`Send now`) replaces the first one, whose result comes with the second. A brief sent
  into a running turn that a hook then refuses is not told to the Supervisor.

## The Supervisor of agent-top

`/supervisor` opens its session: claude with `--tools "" --strict-mcp-config --safe-mode` and a prompt of its own, in the empty
folder `~/.config/agent-top/supervisor` (refused if it is not empty). No process starts before the first message. `/open` is
refused, as claude's own window would give it tools. A file in that folder blocks a new Supervisor, and the message names it.
A brief is read only from what it wrote in a turn that ended well: the line
that starts with `START_BRIEF`, to the end of the answer, at most 50 lines and 8192 bytes, one per answer. It is not saved: after
a restart, ask again. Resuming that session from `/history` gives an ordinary session with tools, and nothing of it is offered.

It writes `START_BRIEF <title>` and no id. agent-top gives the id `SB-<date>-<nn>` when it receives the brief, by creating
`pool/ids/<id>` with `O_EXCL`, so no window and no later start gives it again; an id that the model wrote all the same is
replaced. The id is in the text that you approve, and the limit of 8192 bytes counts it. If no id can be made, the reason is
said, the brief is kept and tried again while agent-top runs. A newer brief of the same Supervisor replaces the one of it that
waits, with a note in its conversation. A brief whose text, the id aside, was sent before is marked
`THE SAME TEXT WAS SENT BEFORE`; a hash of each sent brief is kept in `pool/supervisor.sent`, so this holds after a restart.
A brief of the external Supervisor keeps its id as written.

To choose its model and effort: Alt+P (on its row or in its chat), or in its chat a bare `/model`, `/model NAME`,
`/effort LEVEL` or a bare `/effort`; also in the panel BINDING & TELEMETRY (Right on its row, or a click on the line with its
model and effort), where its prompt, rules and tools are shown as fixed. A click in that panel while it does not have the
keys only gives it the keys and marks the line; a click while it has them is Enter on that line. So it is for a role. The
clicked line stays in its row, so that a second click there does not reach another one. `/model NAME`
and `/effort LEVEL` also go while a brief waits: they answer nothing, and a refused one is said in the status line too. `/effort default` resets the effort to the CLI's default. What the CLI accepts is saved in
`~/.config/agent-top/supervisor.json` (under `$XDG_CONFIG_HOME` if set) and survives a restart.

## The project folder of the Supervisor

A Supervisor of agent-top is bound to a project folder when it is made: the folder of new conversations at that moment, or the one typed after `+ add`. Its
briefs go to the CoS of that folder, wherever the window is when its turn starts or ends. `/cd` elsewhere does not change it.
`/cd` typed in its own conversation binds it to the new folder (and moves the window there), only while it is idle and no
brief waits; else it says why not. A relative path there counts from its folder; a bare `/cd` binds it to the home folder. In that chat `/cd` is always
agent-top's, also if claude has a `cd` command of its own. The header, the `SUPERVISOR` row and the area
above the list show the bound folder. Its process still runs in the empty folder, without tools. A brief that waits counts as
"need you" on the top line from any folder; its cost counts in the total of its project folder. A file of an inbox goes to the
folder of its pool, as before.

## Starting another Supervisor

One agent-top window has one Supervisor for each project folder. Each has its own row, name, state, model, brief and pushback.

After a restart they are in the list again, "not started": name, folder, model and effort come back, never the conversation, a
brief, a pushback or an approval. Nothing starts before your first message: a pushback that waits for it stays until then.
`/supervisor` and inbox briefs never fall back to one of these for another folder: the folder of the window gets its own. The
one of the folder of the window is marked.
They are in `$XDG_CONFIG_HOME/agent-top/supervisors.json` (mode 600, else `~/.config`), written on add, rename, close, `/cd`
and a change of model or effort.

- A folder that is gone is shown as `not found`: it can be closed, and is started only once the folder is back.
- A broken entry is left out and said; it stays in the file. A file that is damaged, too big, a link or of another kind is
  not used and not written: repair or remove it.
- A model or effort that is not a valid one is replaced by the default, and that is said. Whether claude still has a model of
  that name is only seen at the first message.

| Action | On the row | Command |
|---|---|---|
| Add | Enter or a click on `+ add` | `/supervisor new [NAME]` (for the folder of the window) |
| Open, switch | Up/Down and Enter, or a click; Left goes back | `/supervisor NAME`; a bare `/supervisor`: the one whose brief waits longest, else the last used |
| Rename | Ctrl+R | `/rename NAME` in its chat |
| Stop the turn, then close | Ctrl+X, again within 2 seconds | `/stop`; `/supervisor close` |
| Model, effort | Alt+P; Right for the panel | `/model`, `/effort` |

`+ add` asks for the folder, with that of the window filled in; Ctrl+U clears it and Tab completes another one. A folder that has
a Supervisor opens that one, and the status line says so; a folder inside that of another, or around it, gives a warning. A name
is the folder name, at most 24 columns, unlike the others (a number is added); `help`, `new` and `close` are refused. `/cd` in a
Supervisor's chat is refused for a folder that another one has. Nothing starts before the first message.

Closing ends the process of that Supervisor and no other. With a brief that waits you are asked, `Keep it open` is chosen, and
`Close` denies the brief, or takes back one that was approved and still waits. A team at work goes on; its pushback stays red and goes to Telegram, and no other Supervisor is told.
A brief of an inbox is asked in the Supervisor of its folder; if there is none, in the last used one, or a new one is made.

A second agent-top window has its own Supervisors. The code allows this, but it is not documented or tested as supported.
Run it from the project folder whose CoS should get the briefs:

```sh
cd /path/to/project && ~/.local/bin/agent-top
```

Then type `/supervisor`; nothing starts before the first message.

**A second external Supervisor, under its own uid, is not supported.** `/supervisor` beside the external one is the documented
pair (see the top of this page and the [operator setup](#setup-by-the-operator-agent-top-never-does-this); a machine without
`/etc/agent-top` has no external one). An external brief keeps its id as written, so it can repeat an id; both briefs wait.
An external Supervisor cannot be doubled: there is one `/etc/agent-top/supervisor_uid` and one `inbox` per pool.

**Running two is not safe:**

- Ids of briefs written in agent-top are unique across windows; an external brief keeps the id that was written.
- A different inbox brief with a reused id withdraws the older one that waits, with a note.
- `THIS ID WAS SENT BEFORE` looks only at the conversations of its own window.
- A pushback from a session outside agent-top can reach the Supervisor of both windows (read from the code, not tried).
- Each window has its own CoS, so Approve in the second one can start another CoS in the same folder.
- With Telegram on, two windows take each other's button presses.
- All windows share `$XDG_CONFIG_HOME/agent-top/supervisor.json` (the saved model and effort), written without a lock: the last
  change wins, and the file then holds that window's whole choice. An open Supervisor keeps its own choice and restarts with
  it; the file only seeds a new one (one added later).
- `supervisors.json` is changed under a lock, one folder's entry at a time: no window loses what another one wrote, and of one
  folder the last change wins. A window that changes a Supervisor which another one closed writes it down again.

One inbox file is locked (`flock`), so two windows do not send it at the same time.

Support would need, with the owner's approval (none of it is done): a single Telegram poller, and a pushback that reaches only
the window that wrote the brief.

## The area on the board

The left panel has a `SUPERVISOR` group above the team roles: one line for each, the marked one with model, effort and the
folder whose CoS gets its briefs, and `+ add` last. What needs you is first: `brief waits` (yellow), `pushback` (red, only the
Supervisor whose brief was refused), then `failed`, `working`, `done` (green until it was opened). At most three are shown, then
the list scrolls. It never takes the row of a role; where it has no room, one line `SUPERVISOR 3 · 1 brief waits` says that
they are there. In Flow all of them stand under the `SUPERVISOR` heading: none is a role of the team, and `@role` never reaches
one.

Flow shows up to three rows above the list, once there is a Supervisor, a Supervisor uid or a pushback, and the window is high
enough: the Supervisor that needs you most, the brief that waits (`WAITING_HUMAN_APPROVAL`) or runs, and the newest pushback not seen. A
click on a row opens its conversation.

## Pushbacks

A job that ends with `PUSHBACK_ALERT` is red on the board and counted at the top until it is opened. So is a turn of the Chief
of Staff of a team that ends with one. The Supervisor of
agent-top that wrote the brief gets it as a message with `alert_id`, `brief_id`, `role`, job and `brief_title`, masked, once,
when it is idle and no request waits, also if `/cd` has bound it to another folder since (the message then says so). Only if
the author is not known, the Supervisor of the project folder of that work gets it, also those that the hook wrote for claude
sessions outside agent-top (ended since agent-top started). A pushback on an external brief is told to no Supervisor of
agent-top. One that nobody can take holds up no other: it stays red on the board and goes to Telegram. None is ever started
for it. What it answers can hold a brief, which is asked for like any other.

The author of a brief stays with the Chief of Staff until the next brief, or until you send it a message of your own while it
is idle (a slash command does not count, and nor does a message sent while it works). From then on its pushbacks are routed by
folder. So after your own message, a pushback on an external brief can reach the Supervisor of that folder.

## Brief files

- `<pool>/inbox/*.md`: UTF-8, begins with `START_BRIEF`, at most 50 lines and 8192 bytes. It is asked for as above; once approved
  it goes to the CoS, and waits while that works (see above). Without a CoS it stays. Anything else is refused and said once, never cut.
- A new version of a brief id in an inbox withdraws the older one that waits, with a note; it is written to the ledger. Approve
  of a file that is gone or was changed since it was asked for sends nothing.
- Taken only if the folder `inbox` and the file belong to the Supervisor uid, neither is writable by group or others, the file
  is a regular file with one name, and no symlink is followed.
- No part of the path from `/` to `inbox` may be a symlink: a symlinked config dir (or home) disables intake, said once.
- Nothing on a FUSE mount (`fuse`, `fuse.*`, `fuseblk`) is taken, as its server can claim any owner; this is read from the
  opened folder and file, so a mount on a parent counts. If the mount cannot be told, the brief is refused.
- Nothing whose mount source is a loop device (`/dev/loop*`) is taken: an image can hold any owner uid.
- A brief is taken once: inode, mtime and content are written to `pool/supervisor.consumed` when you deny it, or when the CLI of
  the CoS says that it took that message (by its id); how the turn ends does not count. If a prompt hook refuses it, the line ends in
  `refused`, the CoS shows a note, and it is not sent again. It is dropped, and stays eligible, if it was never written to
  the CLI (queued and then cleared by Esc or quit, or the CLI did not start) or the CLI confirms that it cancelled it;
  after Esc or a failure it is asked for again after the next turn. Written to a CLI that ends without naming it, it is unconfirmed: a
  note, and it is not sent again. It can still be sent again if agent-top is hard-killed, or quits while the CLI outlives
  the close wait, before the line is written. While another agent-top holds the ledger lock, the line is written at a
  later look. A renamed file is still the same one; the same text written anew is a new one. A skipped brief is said once.
  A damaged ledger turns intake off until it is repaired and agent-top restarted. Only claude can be the CoS.
- `<pool>/outbox/pushback-*.md`: a role report that begins with `PUSHBACK_ALERT`, secrets and control characters masked.
  Over 39 lines it is `too-long-*.md` (whole) and agent-top shows `PushbackTooLong`.
- `<pool>` is `~/.config/agent-top/pool/<first 16 hex of sha256 of the real path of the work folder>` (under
  `$XDG_CONFIG_HOME` if set).

## Telegram

Optional, `agent_system/observe/_wtele.py`, stdlib only, no inbound port (long polling). It runs only while agent-top is open.
Every waiting brief and every `PUSHBACK_ALERT` goes to your own bot; a brief has Approve and Deny. `/supervisor help` says
whether it is on and shows these steps.

1. Message `@BotFather`: `/newbot`, and take the token. Open the new bot, press Start and send it one message.
2. `install -m 600 /dev/null ~/.config/agent-top/telegram.json` (under `$XDG_CONFIG_HOME` if set), and write into it with an
   editor `{"token": "<the token>", "chat_id": <your id>}`. `/supervisor help` shows a command that prints the id and keeps
   the token out of the command line.
3. Restart agent-top. Without the file it is off. A file that is a symlink, not yours, or readable by group or others is
   refused and said once.

What is enforced:

- Only a button pressed by `chat_id` in its private chat with the bot counts. Everything else, all text included, is dropped
  without an answer. Updates queued before the start are discarded.
- Each request has a random single-use nonce bound to its exact text. A brief that was answered, denied, sent or replaced by
  a new version of its id cannot be approved. Approve does what the key in the dialog does (`Live.answer`), and the dialog
  closes. Hidden and blank characters (also variation selectors, so also in emoji) are named. Different briefs that wait at the same time can each be approved, as on the screen.
- The whole text is sent, hidden characters named as in the dialog, in as many messages as needed, buttons on the last one.
  There is **only Deny** if masking changed the text (what you read is not what the CoS gets; this can be a false alarm on
  words like `token=`) or if a part failed to send. Then approve on agent-top.
- Pushbacks are sent once, without buttons, at most 64 KiB (the outbox has the whole text), and stop at the first part
  that fails.

Limits:

- Telegram and its servers see the masked text. Masking knows common secret shapes only.
- A process of your uid, also a role that runs a shell, can read `telegram.json` (and with the token read the messages, send
  you false ones or edit a sent one so that it no longer shows what its button approves) or replace it (your briefs then go
  to another bot, and its owner can approve them). The checks of the file do not stop that.
- One agent-top per bot: two of them take each other's button presses.
- After a long network failure a brief may not reach the phone; it still waits on agent-top.

## Setup, by the operator (agent-top never does this)

This sets up the external Supervisor, one per machine. For a second one see [Starting another Supervisor](#starting-another-supervisor).

```sh
sudo useradd --system --create-home supervisor
sudo install -d -m 0755 /etc/agent-top
id -u supervisor | sudo tee /etc/agent-top/supervisor_uid     # root:root, not group/other writable
sudo chmod 0644 /etc/agent-top/supervisor_uid

P=$HOME/.config/agent-top/pool/<hash>; mkdir -p -m 0700 "$P/outbox"
sudo install -d -o supervisor -g supervisor -m 0755 "$P/inbox"
setfacl -m u:supervisor:x "$HOME" "$HOME/.config" "$HOME/.config/agent-top" "$HOME/.config/agent-top/pool" "$P"
setfacl -m u:supervisor:rx -d -m u:supervisor:r "$P/outbox"
```

Restart agent-top: the uid is read once at start. No file, uid 0 or your own uid: intake is off.

The Supervisor writes a brief with mode 0644 (write `x.tmp`, then rename to `x.md`), and reads `outbox/*.md`. It removes its
briefs once they are handled.

## What this does not protect against

- Any user in the group `docker` or `lxd`, or with `sudo`, is root-equivalent and can forge a brief with the right owner (or
  change the uid file). The owner check cannot stop that. The operator must keep the uid of the agent out of those groups.
- A process of your uid can delete `pool/supervisor.consumed` (inodes, mtimes and hashes of briefs already taken) and so replay a
  genuine brief that is still in an inbox; or rename a pool folder so that a brief not yet taken reaches the CoS of another
  work folder. The Supervisor removing handled briefs limits both.
- Such a process can also take the inbox away, or change or forge files of the outbox: the outbox is not authenticated.
- Only the mount source is looked at: a file system stacked on a loop device (an encrypted or LVM image, source
  `/dev/mapper/*` or `/dev/dm-*`) is not recognised. With no symlink followed, it would have to be mounted on the path itself.
  Not tried with a real image.
- Masking changes bytes: control and invisible format characters go, tabs become spaces, text is NFC, and a report that looks
  like a dump of the environment is replaced as a whole.
