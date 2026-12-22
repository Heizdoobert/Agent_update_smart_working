"""``agent-memory``: stdio MCP server for uid ``agent`` (F-7). Newline-delimited JSON-RPC 2.0, stdlib only.

Two tools: ``inbox_add`` proposes a memory (a human approves it later) and
``approved_search`` reads the approved store. Request content is never logged.
Installed root-owned by ``deploy/trust_boundary/b3/b3_setup.sh``, which pins ``ENTRY``.
"""

from __future__ import annotations

import dataclasses
import json
import sqlite3
import sys
from typing import IO, Any

from agent_system.memory import approved, inbox
from agent_system.memory.learn_gate import LearnRejected

__all__ = ["ENTRY", "main", "serve"]

ENTRY: dict[str, Any] = {
    "command": "/usr/bin/python3.14",
    "args": ["-m", "agent_system.memory.mcp_server"],
    # PYTHONSAFEPATH: "-m" would otherwise put the workspace (cwd) ahead of PYTHONPATH
    "env": {"PYTHONPATH": "/opt/agent-bridge/agent_memory", "PYTHONDONTWRITEBYTECODE": "1", "PYTHONSAFEPATH": "1"},
}

_STRING = {"type": "string"}
TOOLS: list[dict[str, Any]] = [
    {
        "name": "inbox_add",
        "description": "Propose one memory. It stays in the inbox until a human approves it.",
        "inputSchema": {
            "type": "object",
            "properties": {"text": _STRING, "source": _STRING},
            "required": ["text", "source"],
            "additionalProperties": False,
        },
    },
    {
        "name": "approved_search",
        "description": "Search the human-approved memory store.",
        "inputSchema": {
            "type": "object",
            "properties": {"query": _STRING, "top_k": {"type": "integer", "minimum": 1, "maximum": 10}},
            "required": ["query"],
            "additionalProperties": False,
        },
    },
]


class _RpcError(Exception):
    def __init__(self, code: int, message: str) -> None:
        super().__init__(message)
        self.code = code


def _result(text: str, *, error: bool = False) -> dict[str, Any]:
    return {"content": [{"type": "text", "text": text}], "isError": error}


def _call(params: dict[str, Any]) -> dict[str, Any]:
    args = params.get("arguments", {})
    match params.get("name"), args:
        case "inbox_add", {"text": str(text), "source": str(source), **rest} if not rest:
            try:
                return _result(f"added {inbox.inbox_add(text, source, inbox.INBOX_DB)}")
            except LearnRejected as exc:  # its message never quotes the input
                return _result(f"refused: {exc}", error=True)
            except OSError:
                return _result("inbox unavailable", error=True)
        case "approved_search", {"query": str(query), **rest} if not rest.keys() - {"top_k"}:
            top_k = rest.get("top_k", 5)
            if type(top_k) is int and 1 <= top_k <= 10:
                try:
                    hits = approved.approved_search(query, top_k, inbox.APPROVED_DB)
                except (OSError, sqlite3.Error):
                    return _result("approved store unavailable", error=True)
                return _result(json.dumps([dataclasses.asdict(h) for h in hits], ensure_ascii=False))
    raise _RpcError(-32602, "unknown tool or bad arguments")


def _dispatch(method: str, params: dict[str, Any]) -> dict[str, Any]:
    match method:
        case "initialize":
            return {
                "protocolVersion": params.get("protocolVersion", "2025-06-18"),
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "agent-memory", "version": "1"},
            }
        case "ping":
            return {}
        case "tools/list":
            return {"tools": TOOLS}
        case "tools/call":
            return _call(params)
    raise _RpcError(-32601, "method not found")


def _reply(line: bytes) -> dict[str, Any] | None:
    try:
        msg: Any = json.loads(line)
    except (ValueError, RecursionError):
        return {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "parse error"}}
    if not (isinstance(msg, dict) and isinstance(msg.get("method"), str) and isinstance(msg.get("params", {}), dict)):
        return {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "invalid request"}}
    if "id" not in msg:  # a notification gets no reply
        return None
    try:
        return {"jsonrpc": "2.0", "id": msg["id"], "result": _dispatch(msg["method"], msg.get("params", {}))}
    except _RpcError as exc:
        return {"jsonrpc": "2.0", "id": msg["id"], "error": {"code": exc.code, "message": str(exc)}}


def serve(rfile: IO[bytes], wfile: IO[bytes]) -> None:
    """Answer one JSON-RPC message per line until end of input."""
    for line in rfile:
        if line.strip() and (reply := _reply(line)) is not None:
            wfile.write(json.dumps(reply).encode() + b"\n")
            wfile.flush()


def main() -> int:
    if sys.argv[1:] == ["--print-entry"]:
        sys.stdout.write(json.dumps(ENTRY) + "\n")
        return 0
    serve(sys.stdin.buffer, sys.stdout.buffer)
    return 0


if __name__ == "__main__":
    sys.exit(main())
