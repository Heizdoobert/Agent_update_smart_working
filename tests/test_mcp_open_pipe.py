import json
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from agent_system import __version__


def test_mcp_stdio_open_pipe(tmp_path: Path) -> None:
    """Verify MCP replies while stdin stays open and shuts down cleanly on EOF."""
    env = os.environ.copy()
    env["AGENT_SYSTEM_DB_DIR"] = str(tmp_path)

    # Real child stdio is supported on both POSIX and Windows.
    proc = subprocess.Popen(
        [sys.executable, "-m", "agent_system", "mcp"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        env=env,
        text=True,
        encoding="utf-8",
        bufsize=1,
    )

    assert proc.stdout is not None and proc.stdin is not None
    reader = ThreadPoolExecutor(max_workers=1)
    try:
        # 1. Initialize
        init_msg = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2024-11-05",
                "capabilities": {},
                "clientInfo": {"name": "open-pipe-test", "version": "1.0"}
            }
        }
        proc.stdin.write(json.dumps(init_msg) + "\n")
        proc.stdin.flush()

        line = reader.submit(proc.stdout.readline).result(timeout=5)
        assert line, "Server failed to respond to initialize"
        resp = json.loads(line)
        assert resp["id"] == 1
        assert resp["result"]["serverInfo"]["version"] == __version__

        # 2. Notifications/Initialized
        init_done = {"jsonrpc": "2.0", "method": "notifications/initialized"}
        proc.stdin.write(json.dumps(init_done) + "\n")
        proc.stdin.flush()

        # 3. Tools List
        tools_msg = {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}
        proc.stdin.write(json.dumps(tools_msg) + "\n")
        proc.stdin.flush()

        line = reader.submit(proc.stdout.readline).result(timeout=5)
        assert line, "Server failed to respond to tools/list"
        resp = json.loads(line)
        assert resp["id"] == 2

        tools = resp["result"]["tools"]
        assert len(tools) == 15, f"Expected 15 tools, got {len(tools)}"

        # Verify session_id in all tools
        for tool in tools:
            props = tool.get("inputSchema", {}).get("properties", {})
            assert "session_id" in props, f"Tool {tool['name']} missing session_id in inputSchema"

    finally:
        try:
            proc.stdin.close()
            exit_code = proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5)
            raise
        finally:
            reader.shutdown(wait=False, cancel_futures=True)
        proc.stdout.close()
        assert exit_code == 0, f"Server exited with non-zero code: {exit_code}"
