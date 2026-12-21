"""Redaction, truncation and event-size fitting."""

from __future__ import annotations

import hashlib
import json

import pytest

from agent_system.observe import redact

R = "[REDACTED]"


@pytest.mark.parametrize(
    "text",
    [
        "curl -H 'Authorization: Bearer abc.def-123' http://x",
        "key sk-abcdefgh12345678 here",
        "key sk-ant-api03-AAAA_bbb-CCC here",
        "tok ghp_abcdefgh12345678 here",
        "tok gho_abcdefgh12345678 here",
        "tok ghs_abcdefgh12345678 here",
        "tok github_pat_11AAAA_bbbbbbbb here",
        "tok glpat-xyz123abc here",
        "tok xoxb-123-456-abc here",
        "aws AKIAABCDEFGHIJKLMNOP here",
    ],
)
def test_string_patterns_masked(text: str) -> None:
    out = redact.mask_text(text)
    assert R in out
    for secret in ("abc.def-123", "abcdefgh12345678", "AAAA_bbb", "bbbbbbbb", "xyz123abc", "123-456-abc", "ABCDEFGHIJKLMNOP"):
        assert secret not in out


def test_private_key_block_masked() -> None:
    pem = "x -----BEGIN RSA PRIVATE KEY-----\nMIIEabc\ndef\n-----END RSA PRIVATE KEY----- tail"
    out = redact.mask_text(pem)
    assert "MIIEabc" not in out and out.startswith("x ") and R in out
    unterminated = "-----BEGIN PRIVATE KEY-----\n" + "A" * 5000
    out2 = redact.mask_text(unterminated)
    assert "AAAA" not in out2 and out2 == R


def test_env_assignment_keeps_name() -> None:
    out = redact.mask_text("run API_TOKEN=abc123 MY_PASSWORD='a b c' X=1 REDIS_PASSWORD=zz")
    assert "API_TOKEN=[REDACTED]" in out and "MY_PASSWORD=[REDACTED]" in out and "REDIS_PASSWORD=[REDACTED]" in out
    assert "abc123" not in out and "a b c" not in out and "X=1" in out


def test_url_credentials() -> None:
    out = redact.mask_text("git clone https://bob:hunter2@host.example/repo.git")
    assert "hunter2" not in out and "bob" not in out and "://[REDACTED]@host.example/repo.git" in out


def test_redis_cli_and_password_flags() -> None:
    assert "s3cr3t" not in redact.mask_text("redis-cli -h 127.0.0.1 -a s3cr3t ping")
    assert "s3cr3t" not in redact.mask_text("tool --password s3cr3t go")
    assert "s3cr3t" not in redact.mask_text("tool --pass s3cr3t go")
    assert "s3cr3t" not in redact.mask_text("tool --password=s3cr3t go")
    assert redact.mask_text("redis-cli -h host ping") == "redis-cli -h host ping"


def test_env_dump_replaced_wholesale() -> None:
    dump = "\n".join(f"VAR{i}=value{i}" for i in range(5))
    assert redact.mask_text(dump) == f"[REDACTED env dump len={len(dump)}]"
    four = "\n".join(f"VAR{i}=value{i}" for i in range(4))
    assert redact.mask_text(four) == four


def test_key_rule_and_allowlist() -> None:
    obj = {
        "api_key": "a",
        "apiKey": "b",
        "Authorization": "c",
        "Cookie": "d",
        "db_passwd": "e",
        "credentials": "f",
        "session_token": "g",
        "nested": {"x_secret": "h", "list": [{"auth": "i"}, "plain"]},
        "session_id": "S1",
        "agent_id": "A1",
        "tool_use_id": "T1",
        "prompt_id": "P1",
        "transcript_path": "/p/t.jsonl",
        "agent_transcript_path": "/p/a.jsonl",
        "hook_event_name": "PreToolUse",
        "agent_type": "worker-haiku",
        "subagent_type": "worker-haiku",
        "tool_name": "Bash",
    }
    out = redact.mask(obj)
    for k in ("api_key", "apiKey", "Authorization", "Cookie", "db_passwd", "credentials", "session_token"):
        assert out[k] == R, k
    assert out["nested"] == {"x_secret": R, "list": [{"auth": R}, "plain"]}
    for k in redact.SAFE_KEYS:
        if k in obj:
            assert out[k] == obj[k], k
    assert obj["api_key"] == "a"  # input untouched


def test_mask_walks_strings_in_containers_and_is_idempotent() -> None:
    obj = {"cmd": ["echo", "Bearer zzz"], "n": 3, "none": None}
    once = redact.mask(obj)
    assert once == {"cmd": ["echo", R], "n": 3, "none": None}
    assert redact.mask(once) == once


def test_mask_depth_guard() -> None:
    deep: object = "Bearer s"
    for _ in range(200):
        deep = [deep]
    redact.mask(deep)  # must not raise RecursionError


def test_truncate_utf8_boundary_and_hash() -> None:
    text = "é" * 3000  # 2 bytes each
    out, info = redact.pack_text(text)
    assert out is not None and out.endswith(redact.MARKER)
    raw = out.encode("utf-8")
    assert len(raw) <= redact.TEXT_LIMIT
    raw.decode("utf-8")  # valid
    assert info == {"truncated": True, "orig_len": 6000, "sha256": hashlib.sha256(text.encode()).hexdigest()}
    short, info2 = redact.pack_text("hello")
    assert short == "hello" and info2 == {"truncated": False, "orig_len": 5, "sha256": None}


def test_pack_text_serializes_and_redacts_objects() -> None:
    out, _ = redact.pack_text({"tool": "x", "api_key": "k", "cmd": "Bearer q"})
    assert out is not None
    d = json.loads(out)
    assert d == {"tool": "x", "api_key": R, "cmd": R}
    assert redact.pack_text(None) == (None, None)


def test_pack_text_hash_is_of_redacted_text() -> None:
    _, info = redact.pack_text("x " * 3000 + "Bearer secretvalue")
    assert info is not None
    assert info["sha256"] == hashlib.sha256(redact.mask_text("x " * 3000 + "Bearer secretvalue").encode()).hexdigest()


def _event(**kw: object) -> dict[str, object]:
    ev: dict[str, object] = {"v": 1, "input": None, "output": None, "meta": {}, "truncated": False, "orig_len": {}, "sha256": {}}
    ev.update(kw)
    return ev


def test_fit_under_cap_unchanged() -> None:
    ev = _event(input="a" * 100)
    before = json.dumps(ev)
    assert json.dumps(redact.fit(ev)) == before


def test_fit_shrinks_output_then_input_then_meta() -> None:
    ev = _event(input="i" * 2000, output="o" * 2000, meta={"d": "m" * 6000})
    out = redact.fit(ev)
    assert redact.size(out) <= redact.EVENT_LIMIT and out["truncated"] is True
    ev = _event(input="i" * 2000, output="o" * 2000, meta={f"k{i}": "m" * 100 for i in range(200)})
    out = redact.fit(ev)
    assert redact.size(out) <= redact.EVENT_LIMIT
    ev = _event(input="i" * 100, output="o" * 100, meta={"d": "é" * 9000})
    out = redact.fit(ev)
    assert redact.size(out) <= redact.EVENT_LIMIT and out["input"] == "i" * 100
    ev = _event(input="i" * 100, output="o" * 100, meta={"a": "x"}, cwd="c" * 9000)
    out = redact.fit(ev)  # last resort drops input and output
    assert out["input"] is None and out["output"] is None
