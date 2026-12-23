"""Windows behaviour of hook.py / forwarder.py / _win.py."""

from __future__ import annotations

import datetime as dt
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

if sys.platform != "win32":
    pytest.skip("Windows only", allow_module_level=True)

from agent_system.observe import _win, forwarder, hook  # noqa: E402

PKG = Path(hook.__file__).parent
PAYLOAD = {"hook_event_name": "UserPromptSubmit", "session_id": "s-win", "prompt": "hello windows"}
NOW = dt.datetime.now(dt.UTC)


def run_hook(script: Path, spool: str, cwd: Path) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(
        [sys.executable, "-s", "-P", str(script)], input=json.dumps(PAYLOAD).encode(), cwd=cwd,
        env={**os.environ, "AGENT_EVENTS_DIR": spool}, capture_output=True, timeout=60,
    )  # fmt: skip


@pytest.mark.parametrize("standalone", [False, True])
def test_hook_really_writes(tmp_path: Path, standalone: bool) -> None:
    src = PKG
    if standalone:
        src = tmp_path / "copy"
        src.mkdir()
        for n in ("hook.py", "redact.py", "_win.py"):
            shutil.copy(PKG / n, src / n)
    spool = tmp_path / "spool"
    r = run_hook(src / "hook.py", str(spool), tmp_path)
    assert (r.returncode, r.stdout, r.stderr) == (0, b"", b"")
    (f,) = spool.glob("events-*.jsonl")
    raw = f.read_bytes()
    assert b"\r" not in raw and raw.endswith(b"\n")
    ev = json.loads(raw)
    assert ev["session_id"] == "s-win" and ev["input"] == "hello windows"
    assert ev["uid"] == _win.user_sid() and ev["uid"].startswith("S-1-") and ev["user"]


def test_concurrent_appends(tmp_path: Path) -> None:
    code = (
        "import sys,datetime as dt; from agent_system.observe import hook\n"
        "for i in range(50):\n"
        "    assert hook.append(sys.argv[1], f'{sys.argv[2]}-{i}-{\"x\"*2000}\\n'.encode(), dt.datetime(2030,1,1))\n"
    )
    spool = tmp_path / "spool"
    env = {**os.environ, "PYTHONPATH": str(PKG.parents[1])}
    procs = [subprocess.Popen([sys.executable, "-c", code, str(spool), str(k)], env=env) for k in range(8)]
    assert [p.wait(timeout=60) for p in procs] == [0] * 8
    lines = (spool / "events-20300101.jsonl").read_bytes().split(b"\n")[:-1]
    assert sorted(lines) == sorted(f"{k}-{i}-{'x' * 2000}".encode() for k in range(8) for i in range(50))


def test_rename_and_unlink_while_reader_holds(tmp_path: Path) -> None:
    spool = str(tmp_path / "s")
    assert hook.append(spool, b"a\n", NOW)
    path = os.path.join(spool, f"events-{NOW:%Y%m%d}.jsonl")
    opened = forwarder._open_regular(path, _win.owner_sid(spool))
    assert opened is not None
    fd, st = opened
    try:
        assert st.st_size == 2 and st.st_nlink == 1 and st.st_ino
        assert hook.append(spool, b"b\n", NOW)
        os.rename(path, path + ".old")
        os.unlink(path + ".old")
        assert _win.pread(fd, 10, 0) == b"a\nb\n"
    finally:
        os.close(fd)


def test_rotate_removes_old_own_files(tmp_path: Path) -> None:
    spool = tmp_path / "s"
    spool.mkdir()
    old = spool / "events-20000101.jsonl"
    old.write_bytes(b"x\n")
    assert hook.append(str(spool), b"a\n", NOW)
    assert not old.exists()


def test_tail_resumes(tmp_path: Path) -> None:
    f = tmp_path / "events-1.jsonl"
    f.write_bytes(b"one\x1a\r\ntwo\n")
    owner = _win.owner_sid(str(tmp_path))
    t = forwarder.tail(str(f), None, 100, 1000, owner)
    assert t is not None and [x for _, x in t.lines] == [b"one\x1a\r", b"two"] and t.uid == owner
    with f.open("ab") as fh:
        fh.write(b"\x1athree\n")
    t2 = forwarder.tail(str(f), t.st, 100, 1000, owner)
    assert t2 is not None and t2.lines == [(10, b"\x1athree")]


def test_junction_hardlink_wrong_owner_refused(tmp_path: Path) -> None:
    real, link = tmp_path / "real", tmp_path / "junction"
    real.mkdir()
    subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(real)], check=True, capture_output=True)
    try:
        with pytest.raises(OSError):
            hook.append(str(link), b"a\n", NOW)
        assert list(real.iterdir()) == []
        (real / "events-20300101.jsonl").write_bytes(b"{}\n")
        args = forwarder.parse_args(["--spool", str(link), "--bridge", "", "--dry-run"])
        args.flow_logs = {}
        assert forwarder.collect(args, {"files": {}}) == ([], {})
    finally:
        os.rmdir(link)
    f = real / "events-20300101.jsonl"
    me = _win.owner_sid(str(real))
    assert forwarder._open_regular(str(f), "S-1-5-18") is None
    os.link(f, tmp_path / "second")
    assert forwarder._open_regular(str(f), me) is None
    assert hook.append(str(real), b"a\n", dt.datetime(2030, 1, 1)) is False
    assert f.read_bytes() == b"{}\n"


def test_devnull_writes_nothing(tmp_path: Path) -> None:
    r = run_hook(PKG / "hook.py", os.devnull, tmp_path)
    assert (r.returncode, r.stdout, r.stderr) == (0, b"", b"")
    assert list(tmp_path.iterdir()) == []
    assert hook.append(os.devnull, b"a\n", NOW) is False


def test_defaults(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    for k in ("AGENT_EVENTS_STATE", "AGENT_EVENTS_SECRET_FILE"):
        monkeypatch.delenv(k, raising=False)
    d = hook.spool_dir({}, "u", str(tmp_path))
    assert forwarder.default_spools("ignored", "/var/x") == [d]
    args = forwarder.parse_args([])
    assert args.spool == [d] and args.flow_logs == {}
    assert args.state.startswith(_win.state_dir()) and args.secret_file.startswith(_win.state_dir())
    with pytest.raises(forwarder.SecretError, match="unsupported on Windows"):
        forwarder.read_secret(args.secret_file)


def test_collect_and_state_roundtrip(tmp_path: Path) -> None:
    spool = tmp_path / "spool"
    assert run_hook(PKG / "hook.py", str(spool), tmp_path).returncode == 0
    args = forwarder.parse_args(["--spool", str(spool), "--bridge", "", "--dry-run"])
    events, files = forwarder.collect(args, {"files": {}})
    assert [e["uid"] for e in events] == [_win.owner_sid(str(spool))] and events[0]["user"]
    path = str(tmp_path / "st" / "state.json")
    state = {"files": files, "roster": {}, "pending": {}}
    forwarder.save_state(path, state)
    forwarder.save_state(path, state)
    assert forwarder.load_state(path) == state


def test_check_dir_creates_private_folders(tmp_path: Path) -> None:
    d = tmp_path / "state" / "events"
    _win.check_dir(str(d))
    assert _win.append(str(d), b"{}\n", NOW)
    (f,) = d.iterdir()
    for p, protected in ((d.parent, True), (d, True), (f, False)):
        script = (
            "$a = Get-Acl -LiteralPath $env:P; $a.AreAccessRulesProtected; "
            "$a.GetAccessRules($true, $true, [System.Security.Principal.SecurityIdentifier]) | "
            "ForEach-Object { $_.IdentityReference.Value }"
        )
        # PowerShell 7 (the CI shell) exports a PSModulePath under which Windows PowerShell cannot load Get-Acl
        env = {k: v for k, v in os.environ.items() if k.upper() != "PSMODULEPATH"}
        r = subprocess.run(
            ["powershell", "-NoProfile", "-Command", script],
            env={**env, "P": str(p), "LOCALAPPDATA": str(tmp_path)}, capture_output=True, text=True, timeout=60, check=True,
        )  # fmt: skip
        flag, *sids = r.stdout.split()
        assert flag == str(protected), p
        assert sorted(sids) == sorted(["S-1-5-18", _win.user_sid()]), p
