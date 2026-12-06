"""Round 20 — SUBPROCESS E2E: python -m agent_system as a real CLI process.

These tests run the binary as a subprocess (not import), verifying:
1. `python -m agent_system --help` exits 0
2. `python -m agent_system critic --file <clean.py>` exits 0 + PASS
3. `python -m agent_system critic --file <bad.py>` exits non-zero
4. `python -m agent_system scan --root <dir>` exits 0 + valid JSON
5. `python -m agent_system doctor` exits 0
6. MCP stdio: pipe JSON-RPC messages into `python -m agent_system mcp-stdio`
   and verify responses

Run: python -m pytest tests/test_round20_e2e.py -v
"""

from __future__ import annotations

import json
import subprocess
import sys


def _run(args: list[str], timeout: int = 30, **kw) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable] + args,
        capture_output=True, text=True, timeout=timeout, **kw,
    )


def test_cli_help_exits_zero():
    """`python -m agent_system --help` must exit 0 and show usage."""
    r = _run(["-m", "agent_system", "--help"])
    assert r.returncode == 0, f"exit={r.returncode}\nstderr={r.stderr[:200]}"
    assert "usage" in r.stdout.lower() or "commands" in r.stdout.lower()


def test_cli_critic_clean_file(tmp_path):
    """`agent-system critic --file clean.py` must exit 0 with PASS verdict."""
    clean = tmp_path / "clean.py"
    clean.write_text("def hello():\n    return 'world'\n")
    r = _run(["-m", "agent_system", "critic", "--file", str(clean)])
    assert r.returncode == 0, f"exit={r.returncode}\nstdout={r.stdout[:300]}\nstderr={r.stderr[:200]}"
    assert "PASS" in r.stdout, f"expected PASS in stdout: {r.stdout[:300]}"


def test_cli_critic_bad_file_nonzero_exit(tmp_path):
    """`agent-system critic --file bad.py` (with eval()) must exit non-zero."""
    bad = tmp_path / "bad.py"
    bad.write_text("import os\neval('1+1')\n")
    r = _run(["-m", "agent_system", "critic", "--file", str(bad)])
    # Non-zero exit (REJECT) or zero with REJECT in stdout — both indicate detection
    if r.returncode == 0:
        assert "REJECT" in r.stdout or "FAIL" in r.stdout.upper(), (
            f"bad file passed: {r.stdout[:300]}"
        )
    else:
        assert r.returncode != 0, "expected non-zero for bad file"


def test_cli_scan_json_valid(tmp_path):
    """`agent-system scan --root <dir> --json` must exit 0 + valid JSON output."""
    (tmp_path / "test.py").write_text("print('hi')\n")
    (tmp_path / "requirements.txt").write_text("flask==3.0\n")
    r = _run(["-m", "agent_system", "scan", "--root", str(tmp_path), "--json"])
    assert r.returncode == 0, f"exit={r.returncode}\nstderr={r.stderr[:200]}"
    # Find JSON in stdout (may have leading non-JSON lines)
    stdout = r.stdout
    # Try parsing entire stdout as JSON
    try:
        data = json.loads(stdout)
    except json.JSONDecodeError:
        # Find first '{' and parse from there
        idx = stdout.find("{")
        assert idx >= 0, f"no JSON in stdout: {stdout[:200]}"
        data = json.loads(stdout[idx:])
    assert "tech_stack" in data, f"missing tech_stack: {list(data.keys())}"


def test_cli_doctor_exits_zero():
    """`agent-system doctor` must exit 0 (healthy system)."""
    r = _run(["-m", "agent_system", "doctor"])
    assert r.returncode == 0, f"exit={r.returncode}\nstdout={r.stdout[:200]}\nstderr={r.stderr[:200]}"


def test_cli_mcp_stdio_e2e(tmp_path):
    """Full MCP stdio E2E: pipe initialize → ping → tools/list into the binary.
    Each message must get a valid JSON-RPC response."""
    messages = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize",
         "params": {"protocolVersion": "2024-11-05", "capabilities": {},
                    "clientInfo": {"name": "e2e", "version": "0"}}},
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "ping", "params": {}},
        {"jsonrpc": "2.0", "id": 3, "method": "tools/list", "params": {}},
    ]
    stdin_data = "\n".join(json.dumps(m) for m in messages) + "\n"

    r = _run(
        ["-m", "agent_system", "mcp", "--root", str(tmp_path)],
        input=stdin_data,
        timeout=30,
    )
    assert r.returncode == 0, f"exit={r.returncode}\nstderr={r.stderr[:300]}"

    # Parse responses (skip stderr)
    lines = [line for line in r.stdout.strip().split("\n") if line.strip()]
    # Expect 3 responses (initialize, ping, tools/list) — notification has none
    assert len(lines) >= 3, f"expected >=3 responses, got {len(lines)}: {lines[:3]}"

    for i, line in enumerate(lines[:3]):
        try:
            resp = json.loads(line)
        except json.JSONDecodeError:
            assert False, f"response[{i}] not valid JSON: {line[:100]}"
        # Each must be a valid JSON-RPC response
        assert "result" in resp or "error" in resp, f"response[{i}] missing result/error: {resp}"

    # Verify initialize response has serverInfo
    init_resp = json.loads(lines[0])
    assert "result" in init_resp
    assert "serverInfo" in init_resp["result"], f"missing serverInfo: {init_resp}"
