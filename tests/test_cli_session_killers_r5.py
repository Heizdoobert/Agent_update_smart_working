"""Exact-output killers for cli.commands.session (mutation round 5).

Every test drives the real CLI entry (``main``) or the ``cmd_session`` handler
in-process against a real SQLite DB in a tmp directory. Nothing is mocked:
the storage boundary is the real ``SQLiteStore``. Sessions are backdated with a
direct SQL UPDATE only where the test needs a deterministic ``updated_at``.
"""

from __future__ import annotations

import argparse
import sqlite3
from collections.abc import Iterator
from contextlib import closing
from pathlib import Path

import pytest

from agent_system.cli.commands.session import cmd_session
from agent_system.cli.main import main
from agent_system.core.session import SessionManager


@pytest.fixture(autouse=True)
def isolated_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    db_dir = tmp_path / "db"
    monkeypatch.setenv("AGENT_SYSTEM_DB_DIR", str(db_dir))
    monkeypatch.setenv("AGENT_SYSTEM_NO_EMBED", "1")
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.chdir(tmp_path)
    yield db_dir


def run(capsys: pytest.CaptureFixture[str], argv: list[str]) -> tuple[int, str, str]:
    rc = main(argv)
    captured = capsys.readouterr()
    return rc, captured.out, captured.err


def backdate(db_dir: Path, session_id: str, ts: float) -> None:
    with closing(sqlite3.connect(db_dir / "agent_system.db")) as conn, conn:
        conn.execute("UPDATE sessions SET updated_at = ? WHERE session_id = ?;", (ts, session_id))


def set_kv(capsys: pytest.CaptureFixture[str], sid: str, key: str, value: str) -> None:
    rc, _, _ = run(capsys, ["session", "set", "--id", sid, "--key", key, "--value", value])
    assert rc == 0


# ── list ──────────────────────────────────────────────────────────────────


def test_list_on_empty_store_prints_empty_json_array(capsys: pytest.CaptureFixture[str]) -> None:
    rc, out, err = run(capsys, ["session", "list"])
    assert rc == 0
    assert out == "[]\n"
    assert err == ""


def test_list_orders_most_recently_updated_first(capsys: pytest.CaptureFixture[str], isolated_env: Path) -> None:
    set_kv(capsys, "s_old", "k", "v")
    set_kv(capsys, "s_new", "k", "v")
    backdate(isolated_env, "s_old", 1000.0)
    backdate(isolated_env, "s_new", 2000.0)

    rc, out, err = run(capsys, ["session", "list"])
    assert rc == 0
    assert out == '[\n  "s_new",\n  "s_old"\n]\n'
    assert err == ""


def test_list_after_delete_omits_removed_session(capsys: pytest.CaptureFixture[str]) -> None:
    set_kv(capsys, "s1", "k", "v")
    set_kv(capsys, "s2", "k", "v")
    rc, _, _ = run(capsys, ["session", "delete", "--id", "s1"])
    assert rc == 0

    rc, out, _ = run(capsys, ["session", "list"])
    assert rc == 0
    assert out == '[\n  "s2"\n]\n'


# ── get ───────────────────────────────────────────────────────────────────


def test_get_missing_session_reports_on_stderr_and_returns_1(capsys: pytest.CaptureFixture[str]) -> None:
    rc, out, err = run(capsys, ["session", "get", "--id", "ghost"])
    assert rc == 1
    assert out == ""
    assert err == "Session 'ghost' not found.\n"


def test_get_prints_indented_json_with_raw_unicode(capsys: pytest.CaptureFixture[str]) -> None:
    set_kv(capsys, "s1", "lang", "tiếng Việt")

    rc, out, err = run(capsys, ["session", "get", "--id", "s1"])
    assert rc == 0
    assert out == '{\n  "lang": "tiếng Việt"\n}\n'
    assert err == ""


def test_get_empty_session_prints_empty_object(capsys: pytest.CaptureFixture[str]) -> None:
    SessionManager().create_session("blank")

    rc, out, err = run(capsys, ["session", "get", "--id", "blank"])
    assert rc == 0
    assert out == "{}\n"
    assert err == ""


def test_get_nested_data_uses_two_space_indent(capsys: pytest.CaptureFixture[str]) -> None:
    SessionManager().create_session("nest", initial_data={"n": 1, "nest": {"x": [1, 2]}})

    rc, out, _ = run(capsys, ["session", "get", "--id", "nest"])
    assert rc == 0
    assert out == '{\n  "n": 1,\n  "nest": {\n    "x": [\n      1,\n      2\n    ]\n  }\n}\n'


# ── set ───────────────────────────────────────────────────────────────────


def test_set_reports_session_key_and_value(capsys: pytest.CaptureFixture[str]) -> None:
    rc, out, err = run(capsys, ["session", "set", "--id", "s1", "--key", "a", "--value", "v1"])
    assert rc == 0
    assert out == "Updated session 's1': a = v1\n"
    assert err == ""


def test_set_persists_value_readable_by_get(capsys: pytest.CaptureFixture[str]) -> None:
    set_kv(capsys, "s1", "a", "v1")

    _, out, _ = run(capsys, ["session", "get", "--id", "s1"])
    assert out == '{\n  "a": "v1"\n}\n'


def test_set_overwrites_same_key_and_keeps_other_keys(capsys: pytest.CaptureFixture[str]) -> None:
    set_kv(capsys, "s1", "a", "v1")
    set_kv(capsys, "s1", "b", "v2")
    set_kv(capsys, "s1", "a", "v3")

    _, out, _ = run(capsys, ["session", "get", "--id", "s1"])
    assert out == '{\n  "a": "v3",\n  "b": "v2"\n}\n'


def test_set_keeps_created_at_and_advances_updated_at(capsys: pytest.CaptureFixture[str], isolated_env: Path) -> None:
    set_kv(capsys, "s1", "a", "v1")
    backdate(isolated_env, "s1", 1000.0)
    before = SessionManager().get_session("s1")
    assert before is not None
    created = before.created_at

    set_kv(capsys, "s1", "a", "v2")

    after = SessionManager().get_session("s1")
    assert after is not None
    assert after.created_at == created
    assert after.updated_at > 1000.0


def test_set_on_missing_id_creates_session(capsys: pytest.CaptureFixture[str]) -> None:
    assert SessionManager().get_session("fresh") is None
    set_kv(capsys, "fresh", "k", "v")

    session = SessionManager().get_session("fresh")
    assert session is not None
    assert session.data == {"k": "v"}


# ── delete ────────────────────────────────────────────────────────────────


def test_delete_existing_reports_true_and_removes_session(capsys: pytest.CaptureFixture[str]) -> None:
    set_kv(capsys, "s1", "a", "v1")

    rc, out, err = run(capsys, ["session", "delete", "--id", "s1"])
    assert rc == 0
    assert out == "Deleted session 's1': True\n"
    assert err == ""

    rc, out, err = run(capsys, ["session", "get", "--id", "s1"])
    assert rc == 1
    assert err == "Session 's1' not found.\n"

    _, out, _ = run(capsys, ["session", "list"])
    assert out == "[]\n"


def test_delete_missing_reports_false_and_returns_0(capsys: pytest.CaptureFixture[str]) -> None:
    rc, out, err = run(capsys, ["session", "delete", "--id", "ghost"])
    assert rc == 0
    assert out == "Deleted session 'ghost': False\n"
    assert err == ""


# ── unknown action (unreachable through argparse, reached by direct call) ──


def test_unknown_action_writes_stderr_and_returns_1(capsys: pytest.CaptureFixture[str]) -> None:
    rc = cmd_session(argparse.Namespace(session_action="bogus"))
    captured = capsys.readouterr()
    assert rc == 1
    assert captured.out == ""
    assert captured.err == "Unknown session action.\n"
