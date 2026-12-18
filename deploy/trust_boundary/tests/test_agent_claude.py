import os
import pathlib
import subprocess

import pytest

pytestmark = pytest.mark.skipif(os.geteuid() == 0, reason="non-root runner required")
W = pathlib.Path(__file__).resolve().parents[1] / "b1" / "agent-claude"


def sh(code: str) -> subprocess.CompletedProcess[str]:
  return subprocess.run(["bash", "-c", f"source {W}; {code}"], capture_output=True, text=True)


def test_refuses_when_not_agent() -> None:
  for env in ({}, {"AGENT_CLAUDE_PRINT_ARGV": "1"}):
    r = subprocess.run(["bash", str(W), "-p", "x"], capture_output=True, text=True, env={**os.environ, **env})
    assert r.returncode == 1 and "must run as uid agent" in r.stderr


def test_build_argv() -> None:
  r = sh('build_argv /opt/claude-code/claude /etc/agent-claude-code -p "a b"; printf "%s\\n" "${ARGV[@]}"')
  assert r.stdout.splitlines() == ["/usr/bin/bwrap", "--dev-bind", "/", "/", "--ro-bind", "/etc/agent-claude-code", "/etc/claude-code",
                                   "--die-with-parent", "--", "/opt/claude-code/claude", "-p", "a b"]


def test_checks(tmp_path: pathlib.Path) -> None:
  assert sh("check_policy_dir /etc").returncode == 0                       # root, 755
  assert "not root-owned" in sh(f"check_policy_dir {tmp_path}").stderr
  assert "group/other-writable" in sh("check_policy_dir /tmp").stderr      # root, 1777
  assert "missing" in sh("check_policy_dir /nonexistent-dir").stderr
  assert "must run as uid" in sh("check_user nosuchuser").stderr


def test_check_tree(tmp_path: pathlib.Path) -> None:
  assert sh("check_tree /usr/bin/bash").returncode == 0   # root-owned regular file, 755 (F-15); /usr/bin/env is a symlink on this host
  assert "not root-owned or group/other-writable" in sh(f"check_tree {tmp_path}").stderr
  assert "not root-owned or group/other-writable" in sh("check_tree /tmp").stderr
  assert "missing" in sh("check_tree /nonexistent-dir").stderr


def test_check_tree_symlink() -> None:
  if not os.path.islink("/etc/mtab"):
    pytest.skip("no /etc/mtab symlink")
  assert "not root-owned" in sh("check_tree /etc/mtab").stderr             # root-owned symlink: only the -type l clause rejects it


def test_check_tree_unreadable_fails_closed() -> None:
  r = sh("find() { echo 'find: Permission denied' >&2; return 1; }; check_tree /usr/bin/bash")   # find fails, empty stdout
  assert r.returncode == 1 and "cannot scan" in r.stderr


def test_check_tree_unreadable_real() -> None:
  if not os.path.isdir("/root") or os.access("/root", os.R_OK):
    pytest.skip("/root readable or absent")
  r = sh("check_tree /root")
  assert r.returncode == 1 and "cannot scan" in r.stderr


def test_main_order() -> None:
  r = sh('check_user(){ echo "U:$1"; }; check_policy_dir(){ echo "P:$1"; }; check_tree(){ echo "T:$1"; }; '
         "CLAUDE_BIN=/usr/bin/bash; AGENT_CLAUDE_PRINT_ARGV=1 main -p x")
  lines = r.stdout.splitlines()
  assert lines[:4] == ["U:agent", "P:/etc/agent-claude-code", "T:/etc/agent-claude-code", "T:/usr/bin"]
  assert lines[4] == "/usr/bin/bwrap" and lines[-3:] == ["/usr/bin/bash", "-p", "x"]


def test_main_missing_binary() -> None:
  assert "claude binary missing" in sh('check_user(){ :; }; check_policy_dir(){ :; }; CLAUDE_BIN=/nonexistent/claude; main').stderr
