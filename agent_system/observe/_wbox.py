"""The locked shell of a role that may run commands but not write files: one bubblewrap box, and the hook beside it.

Stdlib only and no module of ours: it runs as a file with `python -I`. `main()` starts the box, `main("inner", tmp)` is
the MCP server in it with the tool `shell`, `main("guard")` is the PreToolUse hook for Read, Grep and that tool.
In the box the home folder is empty but for what `plan` shows, everything is read-only but `tmp`, and network works.
"""

from __future__ import annotations

import contextlib
import fnmatch
import glob
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from typing import Any, NamedTuple

SERVER = "agent-top-box"
TOOL = f"mcp__{SERVER}__shell"
TMP = "/var/tmp/agent-top-box-"  # /tmp is RAM on many machines
MOST = 30_000  # characters of one answer
FLOOD = 100 * 1024 * 1024  # bytes of output on disk at which a command is stopped
MOUNTS = "/proc/self/mountinfo"
# below the home folder, shown although their names begin with a dot
TOOLS = (".gitconfig", ".config/git", ".local/bin", ".local/lib", ".local/opt", ".local/share/uv", ".nvm", ".bun/bin",
         ".cargo/bin", ".rustup", ".venvs", ".claude/CLAUDE.md", ".claude/skills", ".claude/hooks", ".claude/jobs/*/tmp")
# folders that hold keys wherever a variable puts them: they are emptied too, and these names in them are shown again
MOVED = {"CLAUDE_CONFIG_DIR": ("CLAUDE.md", "skills", "hooks", "jobs/*/tmp"), "XDG_CONFIG_HOME": ("git",), "CODEX_HOME": (),
         "XDG_DATA_HOME": ("uv",)}
_SECRET = re.compile(r"TOKEN|SECRET|PASSW|CREDENTIAL|_KEY$|API_?KEY|PAT$|_AUTH$|DSN$|MYSQL_PWD|_COOKIE$", re.I)
# in a setting that a variable gives to git
_GIT_SECRET = re.compile(r"extraheader|authorization:|bearer |token|passw|secret|cookie|gh[pousr]_|github_pat_|glpat-", re.I)
_LOGIN = re.compile(r"://[^/\s:@]*:[^/\s@]+@")  # a password in an address
_NAMED = (".env", ".mcp.json")  # of the project
HIDDEN = "hidden from this role by agent-top\n"


class Plan(NamedTuple):
    roots: list[str]  # folders that are empty in the box, the home folder first
    binds: list[tuple[str, str]]  # (source, where) shown again, read-only
    links: list[tuple[str, str]]  # (target, name) made again in the empty folders
    masks: list[str]  # targets of links from hidden names to places outside
    secrets: list[str]  # .env and .mcp.json of the project


def _under(path: str, folder: str) -> bool:
    a, b = os.path.normcase(path), os.path.normcase(folder)
    return a == b or a.startswith(b.rstrip(os.sep) + os.sep)


def _git(work: str, flag: str) -> str:
    try:
        r = subprocess.run(["git", "-C", work, "rev-parse", flag], capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return ""
    return os.path.realpath(os.path.join(work, r.stdout.strip())) if r.returncode == 0 and r.stdout.strip() else ""


def _aliases(path: str) -> list[str]:
    """The file, also by the other paths that mounts of its disk give it (a bind mount)."""
    try:
        with open(MOUNTS, encoding="utf-8", errors="surrogateescape") as f:  # a space is \040 there
            mounts = [[re.sub(r"\\([0-7]{3})", lambda m: chr(int(m[1], 8)), x) for x in line.split()[2:5]] for line in f]
        dev, root, at = max((m for m in reversed(mounts) if _under(path, m[2])), key=lambda m: len(m[2]))  # the latest of one point
    except (OSError, ValueError):
        return [path]
    inner = os.path.normpath(os.path.join(root, os.path.relpath(path, at)))
    found = (os.path.normpath(os.path.join(a, os.path.relpath(inner, r))) for d, r, a in mounts if d == dev and _under(inner, r))
    return [path, *(p for p in found if os.path.basename(p) in _NAMED and os.path.exists(p) and os.path.samefile(p, path))]


def _secrets(work: str) -> list[str]:
    """.env and .mcp.json of the work folder, of its checkout, of the main one and of the project around a submodule."""
    main = os.path.dirname(_git(work, "--git-common-dir"))
    folders = {work, main or work, *(_git(work, x) or work for x in ("--show-toplevel", "--show-superproject-working-tree"))}
    files = [os.path.realpath(p) for f in folders for n in _NAMED if os.path.isfile(p := os.path.join(f, n))]
    return sorted({a for f in files for a in _aliases(f)})


def plan(work: str) -> Plan:
    """What the box shows of the folders that it empties. Raises ValueError if the work folder itself holds keys."""
    work, home = os.path.realpath(work), os.path.realpath(os.path.expanduser("~"))
    if os.path.dirname(home) == home:
        raise ValueError("there is no home folder to hide")
    if (os.path.dirname(work) == home and os.path.basename(work).startswith(".")) or work == os.path.join(home, ".config"):
        raise ValueError("the work folder holds keys and logins")
    roots, binds, links = [home], [], []
    tools: list[tuple[str, tuple[str, ...]]] = [(home, TOOLS)]
    for name in sorted(os.listdir(home)):
        if not name.startswith(".") and name != "snap":  # snap: the profile of Ubuntu's Firefox, with its logins
            full = os.path.join(home, name)
            if os.path.islink(full):  # never bound through: one that leads to a hidden place stays dangling
                links.append((os.readlink(full), full))
            else:
                binds.append((full, full))
    for var, names in MOVED.items():
        if os.path.isabs(at := os.environ.get(var, "")) and os.path.isdir(at):
            at = os.path.realpath(at)
            shown = not _under(at, home) or any(_under(at, src) for src, _ in binds)
            if shown and not _under(home, at):
                roots.append(at)
                tools.append((at, names))
    more = [p for base, names in tools for name in names for p in glob.glob(os.path.join(glob.escape(base), name))]
    # the interpreter and this file, if agent-top is installed below a folder that is emptied (never a whole part of the home)
    more += [p for p in (sys.prefix, sys.base_prefix, os.path.abspath(__file__))
             if p != home and os.path.dirname(p) != home and any(_under(x, r) for x in (p, os.path.realpath(p)) for r in roots)]
    binds += [(os.path.realpath(p), p) for p in more if os.path.exists(p)]
    if not _under(home, work):  # the home folder itself or one above it would show all
        binds.append((work, work))
    common = _git(work, "--git-common-dir")
    if common and not _under(home, common) and common != os.path.join(home, ".git"):
        binds.append((common, common))
    masks = []
    for base in (home, os.path.join(home, ".config"), os.path.join(home, ".claude")):
        with contextlib.suppress(OSError):
            for name in os.listdir(base):
                full = os.path.join(base, name)
                if (base == home and not name.startswith(".")) or not os.path.islink(full):
                    continue
                at = os.path.realpath(full)
                if not any(_under(at, r) for r in roots) and (os.path.isfile(at) or os.path.isdir(at)):
                    if not _under(at, work) and not any(_under(src, at) for src, _ in binds):
                        masks.append(at)
    return Plan(roots, binds, links, masks, _secrets(work))


def visible(path: str, p: Plan) -> bool:
    """Whether the box shows that real path."""
    if any(_under(path, m) for m in (*p.masks, "/proc", "/run")) or path in p.secrets:
        return False
    top = max((r for r in p.roots if _under(path, r)), key=len, default="")
    return not top or any(_under(src, top) and _under(path, src) for src, _ in p.binds)


def _sockets(p: Plan, tmp: str) -> tuple[list[str], list[str]]:
    """(folders, files) that hide the sockets the box would reach."""
    with open("/proc/net/unix", encoding="utf-8", errors="replace") as f:
        names = {x[7].rstrip("\n") for x in (line.split(None, 7) for line in f) if len(x) == 8}
    folders, files = set(), set()
    keep = [tmp, *p.roots, *(src for src, _ in p.binds)]
    for name in sorted(names):
        at = os.path.realpath(name)
        if not name.startswith("/") or at.startswith("/run/") or not os.path.exists(name) or not visible(at, p):
            continue
        top = "/".join(at.split("/")[:3])  # /tmp/x: new sockets in there stay hidden too
        if at.startswith("/tmp/") and at != top and not any(_under(k, top) for k in keep):
            folders.add(top)
        else:
            files.add(at)
    return sorted(folders), sorted(files)


def argv(tmp: str, work: str) -> list[str]:
    """The bwrap command without what runs in it. `tmp` is the one folder that can be written."""
    p = plan(work)
    hidden = os.path.join(tmp, ".hidden")
    out = [shutil.which("bwrap") or "bwrap", "--unshare-pid", "--unshare-ipc", "--die-with-parent", "--new-session"]
    out += ["--ro-bind", "/", "/", "--dev", "/dev", "--proc", "/proc", "--tmpfs", "/run"]
    if (dns := os.path.realpath("/etc/resolv.conf")).startswith("/run/"):
        out += ["--ro-bind", dns, dns]
    out += ["--tmpfs", p.roots[0]]
    for src, at in p.binds:  # first what lies in the home folder, then the folders emptied inside those
        if src == at and os.path.dirname(at) == p.roots[0]:
            out += ["--ro-bind-try", src, at]
    for target, name in p.links:
        out += ["--symlink", target, name]
    for root in p.roots[1:]:
        out += ["--tmpfs", root]
    for src, at in p.binds:
        if src != at or os.path.dirname(at) != p.roots[0]:
            out += ["--ro-bind-try", src, at]
    folders, files = _sockets(p, tmp)
    for m in [*p.masks, *folders]:
        out += ["--tmpfs", m] if os.path.isdir(m) else ["--ro-bind", "/dev/null", m]
    for m in files:
        out += ["--ro-bind", "/dev/null", m]
    for m in p.secrets:  # not /dev/null: `cp -a` of the project would fail
        out += ["--ro-bind", hidden, m]
    for m in [*p.roots, *folders, *(m for m in p.masks if os.path.isdir(m))]:
        out += ["--remount-ro", m]
    return [*out, "--bind", tmp, tmp, "--chdir", os.path.realpath(work), "--"]


def _env(tmp: str) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items()
           if not (k.startswith(("GIT_CONFIG_KEY_", "GIT_CONFIG_VALUE_")) or _SECRET.search(k) or _LOGIN.search(v))}
    env.pop("DISPLAY", None)
    env.pop("WAYLAND_DISPLAY", None)
    env |= {"TMPDIR": tmp, "XDG_CACHE_HOME": f"{tmp}/.cache", "npm_config_cache": f"{tmp}/.npm"}
    # git's settings from variables are pairs with numbers without a gap: the secret ones go, the rest is numbered again
    pairs = []
    for i in range(int(os.environ.get("GIT_CONFIG_COUNT") or 0)):
        k, v = os.environ.get(f"GIT_CONFIG_KEY_{i}"), os.environ.get(f"GIT_CONFIG_VALUE_{i}")
        if k is not None and v is not None and not (_GIT_SECRET.search(f"{k} {v}") or _LOGIN.search(f"{k} {v}")):
            pairs.append((k, v))
    pairs.append(("commit.gpgsign", "false"))  # the key that signs commits is hidden
    for i, (k, v) in enumerate(pairs):
        env |= {f"GIT_CONFIG_KEY_{i}": k, f"GIT_CONFIG_VALUE_{i}": v}
    return env | {"GIT_CONFIG_COUNT": str(len(pairs))}


def _new_tmp() -> str:
    tmp = tempfile.mkdtemp(prefix=os.path.basename(TMP), dir=os.path.dirname(TMP))
    with open(os.path.join(tmp, ".hidden"), "w", encoding="utf-8") as f:
        f.write(HIDDEN)
    return tmp


def _ready(tmp: str) -> tuple[list[str], str]:
    """(the command, "") if bwrap runs it, else ([], why). Three tries: a socket can vanish before its mount."""
    why = ""
    for _ in range(3):
        try:
            cmd = argv(tmp, os.getcwd())
            r = subprocess.run([*cmd, "true"], capture_output=True, text=True, errors="replace", timeout=30)
        except ValueError as e:
            return [], str(e)
        except (OSError, subprocess.SubprocessError) as e:
            why = str(e)
            continue
        if r.returncode == 0:
            return cmd, ""
        why = (r.stderr.strip().splitlines() or ["bwrap failed"])[-1]
    return [], why


def probe() -> str:
    """Why this machine cannot start the box, "" if it can."""
    if not shutil.which("bwrap"):
        return "bubblewrap is not installed"
    try:
        tmp = _new_tmp()
    except OSError as e:
        return f"no temp folder: {e.strerror}"
    try:
        why = _ready(tmp)[1]
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    if why.startswith(("the work folder", "there is no home")):
        return why
    return "the system refuses bubblewrap" if why else ""


def _sweep() -> None:
    """Remove our temp folders that are older than a week."""
    for old in glob.glob(f"{TMP}*"):
        with contextlib.suppress(OSError):
            st = os.lstat(old)
            if st.st_uid == os.getuid() and time.time() - st.st_mtime > 7 * 86400:
                shutil.rmtree(old, ignore_errors=True)


def _start() -> int:
    if sys.platform != "linux" or not shutil.which("bwrap"):
        print("agent-top: no shell, bubblewrap is not installed", file=sys.stderr)
        return 1
    _sweep()
    tmp = _new_tmp()
    cmd, why = _ready(tmp)
    if why:
        print(f"agent-top: no shell: {why}", file=sys.stderr)
        return 1
    os.execvpe(cmd[0], [*cmd, sys.executable, "-I", os.path.abspath(__file__), "inner", tmp], _env(tmp))


# ---- the server, in the box -------------------------------------------------

_SCHEMA = {
    "name": "shell",
    "description": "Run a bash command in the work folder. The disk can be read; only $TMPDIR can be written. Network works.",
    "inputSchema": {
        "type": "object",
        "properties": {
            "command": {"type": "string"},
            "description": {"type": "string", "description": "what the command does"},
            "timeout": {"type": "number", "description": "seconds, 600 if left out, at most 1500"},
        },
        "required": ["command"],
    },
}


def _run(args: dict[str, Any], stop: threading.Event) -> tuple[str, bool]:
    secs = min(float(args.get("timeout") or 600), 1500)  # claude gives up on a silent call after 30 minutes
    with tempfile.TemporaryFile() as f:  # a file and no pipe: `server &` must not hold the call
        p = subprocess.Popen(["bash", "-c", args["command"]], stdin=subprocess.DEVNULL, stdout=f,
                             stderr=subprocess.STDOUT, start_new_session=True)
        late, end = "", time.monotonic() + secs
        while p.poll() is None and not late:
            if stop.wait(0.1):
                late = "\n[stopped: the call was cancelled]"
            elif time.monotonic() >= end:
                late = f"\n[stopped after {secs:g} s]"
            elif os.fstat(f.fileno()).st_size > FLOOD:
                late = f"\n[stopped: more than {FLOOD} bytes of output; write it to a file in $TMPDIR]"
        if late:
            with contextlib.suppress(ProcessLookupError):
                os.killpg(p.pid, signal.SIGKILL)
        p.wait()
        size = f.seek(0, os.SEEK_END)
        f.seek(0)
        if size <= MOST:
            out = f.read().decode("utf-8", "replace")
        else:
            head = f.read(MOST // 2)
            f.seek(size - MOST // 2)
            tail = f.read().decode("utf-8", "replace")
            out = f"{head.decode('utf-8', 'replace')}\n[... {size - MOST} bytes left out ...]\n{tail}"
    return f"{out}{late}\n[exit code {p.returncode}]", p.returncode == 0


def _serve(tmp: str) -> int:
    lock = threading.Lock()
    mark = os.stat(os.path.join(tmp, ".hidden"))  # before any command: one could put a link in its place
    secrets = _secrets(os.getcwd())

    def say(d: dict[str, Any]) -> None:
        with lock:
            sys.stdout.write(json.dumps({"jsonrpc": "2.0", **d}) + "\n")
            sys.stdout.flush()

    stops: dict[Any, threading.Event] = {}  # of the calls that run

    def call(rid: Any, args: dict[str, Any], stop: threading.Event) -> None:
        try:
            now = {*secrets, *_secrets(os.getcwd())}
            # a file that was replaced from outside has lost its mask
            if any(os.path.exists(p) and not os.path.samestat(os.stat(p), mark) for p in now):
                text, ok = "not run: a hidden file of the project has changed. This role must be started again.", False
            else:
                text, ok = _run(args, stop)
        except (OSError, ValueError, KeyError, TypeError) as e:
            text, ok = f"not run: {e}", False
        stops.pop(rid, None)
        say({"id": rid, "result": {"content": [{"type": "text", "text": text}], "isError": not ok}})

    for line in sys.stdin:
        d = json.loads(line)
        method, rid, params = d.get("method"), d.get("id"), d.get("params") or {}
        if method == "initialize":
            info: dict[str, Any] = {"protocolVersion": params.get("protocolVersion"), "capabilities": {"tools": {}},
                    "serverInfo": {"name": SERVER, "version": "1"}}
            say({"id": rid, "result": info})
        elif method == "tools/list":
            say({"id": rid, "result": {"tools": [_SCHEMA]}})
        elif method == "tools/call":
            stops[rid] = stop = threading.Event()
            threading.Thread(target=call, args=(rid, params.get("arguments") or {}, stop), daemon=True).start()
        elif method == "notifications/cancelled":
            if running := stops.get(params.get("requestId")):
                running.set()
        elif rid is not None:
            say({"id": rid, "result": {}})
    return 0


# ---- the hook ---------------------------------------------------------------

_RANK = {"allow": 0, "ask": 1, "deny": 2}
_PREFIX = re.compile(r"(?:\w+=\S*|sudo|env|nohup|time|command|exec|nice|then|do|else|elif|if|while|until|!"
                     r"|timeout(?:\s+-\S+(?:\s+\d\S*)?)*\s+\d\S*)\s+")


def _parts(command: str) -> list[str]:
    """The command and each command in it, as far as reading the text tells."""
    out = []
    for part in [command, *re.split(r"[;&|\n(){}`]+", command)]:
        part = " ".join(part.split())
        while m := _PREFIX.match(part):
            part = part[m.end():]
        out.append(part)
    return out


def _rules(command: str, settings: dict[str, Any]) -> list[tuple[str, str]]:
    said = []
    for word in ("deny", "ask"):
        for rule in (settings.get("permissions") or {}).get(word) or ():
            if rule == "Bash":
                said.append((word, f"your rule {rule}"))
            elif m := re.fullmatch(r"Bash\((.*)\)", rule, re.S):
                pat = re.sub(r":\*$", " *", m[1])
                pats = [p.replace("[", "[[]").replace("?", "[?]") for p in ([pat, pat[:-2]] if pat.endswith(" *") else [pat])]
                if any(fnmatch.fnmatchcase(part, p) for part in _parts(command) for p in pats):
                    said.append((word, f"your rule {rule}"))
    return said


def _hooks(command: str, data: str, cwd: str, settings: dict[str, Any]) -> list[tuple[str, str]]:
    """What the user's hooks on Bash say. Claude runs those that take this tool itself."""
    said = []
    for group in (settings.get("hooks") or {}).get("PreToolUse") or ():
        matcher = group.get("matcher") or ""
        if matcher in ("", "*") or not re.fullmatch(matcher, "Bash") or re.fullmatch(matcher, TOOL):
            continue
        for h in group.get("hooks") or ():
            # a rule cannot judge quotes, $ and the like: claude runs the hook then
            plain = re.fullmatch(r"[\w\s./:=@,+|&;-]*", command) or not str(h.get("if")).startswith("Bash")
            if h.get("if") and plain and not _rules(command, {"permissions": {"deny": [h["if"]]}}):  # claude runs it only then
                continue
            if h.get("type") != "command":
                said.append(("ask", "a hook of yours on Bash cannot judge this tool"))
                continue
            cmd = [h["command"], *h["args"]] if "args" in h else ["bash", "-c", h["command"]]
            try:
                r = subprocess.run(cmd, input=data, capture_output=True, text=True, errors="replace", cwd=cwd,
                                   timeout=min(h.get("timeout") or 600, 600))
            except (OSError, subprocess.SubprocessError):
                said.append(("ask", "a hook of yours on Bash did not answer"))
                continue
            if r.returncode == 2:
                said.append(("deny", r.stderr.strip()))
                continue
            try:
                o = json.loads(r.stdout)
                new = o.get("hookSpecificOutput") or {}
                if o.get("decision") == "block" or o.get("continue") is False:
                    said.append(("deny", str(o.get("reason") or o.get("stopReason") or "")))
                if "permissionDecision" in new:
                    said.append((new["permissionDecision"], str(new.get("permissionDecisionReason") or "")))
            except (ValueError, AttributeError):  # plain text: it says nothing
                pass
    return said


def _judge_shell(d: dict[str, Any], work: str) -> tuple[str, str]:
    """The strictest answer of the user's Bash rules and hooks, as if Bash ran the command."""
    command = d["tool_input"]["command"]
    base = os.environ.get("CLAUDE_CONFIG_DIR") or os.path.expanduser("~/.claude")
    managed = "/etc/claude-code/managed-settings.json"
    names = [managed, f"{base}/settings.json", f"{work}/.claude/settings.json", f"{work}/.claude/settings.local.json"]
    data = json.dumps({**d, "tool_name": "Bash"})
    said: list[tuple[str, str]] = []
    for name in names:
        if os.path.exists(name):
            with open(name, encoding="utf-8") as f:
                settings = json.load(f)  # broken: the call is denied
            said += _rules(command, settings) + _hooks(command, data, d.get("cwd") or work, settings)
    return max(said, key=lambda x: _RANK.get(x[0], 2), default=("", ""))


def _judge_read(d: dict[str, Any], work: str) -> tuple[str, str]:
    """Read and Grep run outside the box: they get what the box shows, and nothing of its temp folders."""
    inp, cwd = d["tool_input"], d.get("cwd") or work
    # as the tool reads what was typed: without outer spaces, ~ is the home folder
    typed = re.sub(r"^[\s\ufeff]+|[\s\ufeff]+$", "", inp.get("file_path") or inp.get("path") or ".")
    named = os.path.normpath(os.path.join(cwd, os.path.expanduser(typed)))
    if os.sep == "/":
        named = re.sub("^//+", "/", named)
    real = os.path.realpath(named)
    if _under(named, "/proc"):  # self means claude there, not this hook
        return "deny", "agent-top: nothing below /proc for this role"
    # a command can swap a link in $TMPDIR between this look and the read, also one reached by another spelling
    if any(x.startswith(TMP) for x in (named, real, os.path.realpath(os.path.dirname(named)))):
        return "deny", "agent-top: read files in $TMPDIR with shell"
    saved = str(d.get("transcript_path") or "").removesuffix(".jsonl")
    if saved and _under(real, os.path.realpath(os.path.join(saved, "tool-results"))):  # claude tells it to read those
        return "", ""
    p = plan(work)
    # Grep searches everything below its path, and a file that it is given whatever its exclusions say
    if d.get("tool_name") == "Grep" and os.path.basename(real) in _NAMED:
        return "deny", "agent-top: .env and .mcp.json are not shown to this role"
    if not visible(real, p) or (d.get("tool_name") == "Grep" and any(_under(x, real) for x in (*p.roots, *p.masks))):
        return "deny", "agent-top: keys and logins are not shown to this role"
    return "", ""


def _guard() -> int:
    try:
        d = json.load(sys.stdin.buffer)  # UTF-8 also where the code page is another one
        work = os.environ.get("CLAUDE_PROJECT_DIR") or d.get("cwd") or os.getcwd()
        word, why = (_judge_shell if d.get("tool_name") == TOOL else _judge_read)(d, work)
    except Exception as e:  # whatever goes wrong, the call does not pass
        print(f"agent-top: the guard failed: {type(e).__name__}", file=sys.stderr)
        return 2
    out: dict[str, Any] = {}
    if word not in ("", "allow"):
        out = {"permissionDecision": "ask" if word == "ask" else "deny", "permissionDecisionReason": why}
    elif d.get("tool_name") == "Grep":  # no decision goes with it: whether the call may run stays claude's question
        inp = d["tool_input"]
        out = {"updatedInput": {**inp, "glob": " ".join([inp.get("glob") or "", *(f"!{n}" for n in _NAMED)]).strip()}}
    if out:
        out["hookEventName"] = "PreToolUse"
        print(json.dumps({"hookSpecificOutput": out}))
    return 0


def main(*args: str) -> int:
    if args[:1] == ("guard",):
        return _guard()
    if args[:1] == ("inner",):
        return _serve(args[1])
    return _start()


if __name__ == "__main__":
    sys.exit(main(*sys.argv[1:]))
