# Supervisor link of agent-top

A Supervisor is a process under its own uid, outside agent-top. It hands a goal to the Chief of Staff (CoS) of a work folder
and reads the pushbacks of the roles. The intake of briefs is Linux only (it reads `/proc`). Code: `agent_system/observe/_wsuper.py`.

## Behaviour

- `<pool>/inbox/*.md`: UTF-8, begins with `START_BRIEF`, at most 50 lines and 8192 bytes. It goes to the CoS at once, without
  approval; if the CoS works it is queued, without a CoS it stays. Anything else is refused and said once, never cut.
- Taken only if the folder `inbox` and the file belong to the Supervisor uid, neither is writable by group or others, the file
  is a regular file with one name, and no symlink is followed.
- No part of the path from `/` to `inbox` may be a symlink: a symlinked config dir (or home) disables intake, said once.
- Nothing on a FUSE mount (`fuse`, `fuse.*`, `fuseblk`) is taken, as its server can claim any owner; this is read from the
  opened folder and file, so a mount on a parent counts. If the mount cannot be told, the brief is refused.
- Nothing whose mount source is a loop device (`/dev/loop*`) is taken: an image can hold any owner uid.
- A brief is taken once: inode, mtime and content are written to `pool/supervisor.consumed` when the CLI of the CoS says
  that it took that message (by its id); how the turn ends does not count. If a prompt hook refuses it, the line ends in
  `refused`, the CoS shows a note, and it is not sent again. It is dropped, and stays eligible, if it was never written to
  the CLI (queued and then cleared by Esc or quit, or the CLI did not start) or the CLI confirms that it cancelled it;
  after Esc or a failure it goes with the next turn. Written to a CLI that ends without naming it, it is unconfirmed: a
  note, and it is not sent again. It can still be sent again if agent-top is hard-killed, or quits while the CLI outlives
  the close wait, before the line is written. While another agent-top holds the ledger lock, the line is written at a
  later look. A renamed file is still the same one; the same text written anew is a new one. A skipped brief is said once.
  A damaged ledger turns intake off until it is repaired and agent-top restarted. Only claude can be the CoS.
- `<pool>/outbox/pushback-*.md`: a role report that begins with `PUSHBACK_ALERT`, secrets and control characters masked.
  Over 39 lines it is `too-long-*.md` (whole) and agent-top shows `PushbackTooLong`.
- `<pool>` is `~/.config/agent-top/pool/<first 16 hex of sha256 of the real path of the work folder>` (under
  `$XDG_CONFIG_HOME` if set).

## Setup, by the operator (agent-top never does this)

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
