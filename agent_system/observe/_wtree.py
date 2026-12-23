"""A git worktree of its own for a role that writes files. Made here, never removed or merged here: that is up to the user.

They are where claude puts those of its own sub-agents, `.claude/worktrees` of the repository.
"""

from __future__ import annotations

import os
import re
import secrets
import shutil
import subprocess

SECS = 300  # for one git command: a big repository on a slow disk
_OURS = re.compile(r"[\\/]\.claude[\\/]worktrees[\\/](agent-top-[^\\/]+)")


def _git(cwd: str, *args: str) -> tuple[bool, str]:
    """(whether it worked, output or why not). The folder says which repository it is, not a variable of the shell."""
    env = {k: v for k, v in os.environ.items() if k not in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE")}
    try:  # hooks of the project are not run for this
        argv = [shutil.which("git") or "git", "-c", f"core.hooksPath={os.devnull}", *args]
        p = subprocess.run(argv, cwd=cwd, env=env, stdin=subprocess.DEVNULL, capture_output=True, timeout=SECS)
    except (OSError, subprocess.TimeoutExpired) as e:
        return False, f"git: {type(e).__name__}"
    said = (p.stderr if p.returncode else p.stdout).decode("utf-8", "replace").strip("\r\n")
    return not p.returncode, said if not p.returncode else said.split("\n")[-1]


def can(cwd: str) -> bool:
    """Whether the folder is in a work tree of git that has a commit to start from."""
    return _git(cwd, "rev-parse", "--show-toplevel", "HEAD")[0]


def make(cwd: str, role: str) -> tuple[str, str]:
    """(the same folder in a new worktree on a new branch from the last commit, ""), or ("", why there is none)."""
    ok, said = _git(cwd, "rev-parse", "--show-toplevel")
    if ok:
        top, name = os.path.normpath(said), f"agent-top-{role}-{secrets.token_hex(4)}"
        path = os.path.join(top, ".claude", "worktrees", name)
        ok, said = _git(top, "worktree", "add", "-b", name, path, "HEAD")
    if not ok:
        return "", said
    inside = os.path.join(path, _git(cwd, "rev-parse", "--show-prefix")[1])
    return os.path.normpath(inside if os.path.isdir(inside) else path), ""  # a folder that is not in git yet is not there


def home(folder: str) -> str:
    """The folder that such a worktree was made for; any other folder as it is."""
    return _OURS.sub("", folder)


def note(folder: str) -> str:
    """Where the work is, for the user and the lead; "" if the folder is no such worktree."""
    names = _OURS.findall(folder)
    return f"[agent-top] Its files are in the git worktree {folder} (branch {names[-1]}). Nothing was merged." if names else ""
