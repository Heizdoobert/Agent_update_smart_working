"""Zero-dependency Model Context Protocol (MCP) JSON-RPC 2.0 stdio server."""

from __future__ import annotations

import io
import json
import math
import sys
from contextvars import Token
from pathlib import Path
from typing import Any, TextIO

from agent_system import __version__
from agent_system.core import events
from agent_system.core.session import SessionManager
from agent_system.mcp.tools import CognitiveToolsDispatcher
from agent_system.observe import redact

PROTOCOL_VERSION = "2024-11-05"
# ponytail: tool_error fields capped at 256 chars (worst-case escaped line ~3.2 KB). Raise if real errors get cut.
_EVENT_FIELD_CAP = 256


def _json_result(req_id: Any, result: Any) -> str:
    """Format standard JSON-RPC 2.0 success response string."""
    return json.dumps({"jsonrpc": "2.0", "id": req_id, "result": result})


def _json_error(req_id: Any, code: int, message: str) -> str:
    """Format standard JSON-RPC 2.0 error response string."""
    return json.dumps({"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}})


class MCPServer:
    """Compliant Model Context Protocol stdio server implemented with pure standard library."""

    def __init__(
        self,
        root_path: str | Path = ".",
        stdin: TextIO | None = None,
        stdout: TextIO | None = None,
        stderr: TextIO | None = None,
        session_manager: SessionManager | None = None,
    ) -> None:
        self.root_path = Path(root_path).resolve()
        self.stdin = stdin or sys.stdin
        self.stdout = stdout or sys.stdout
        self.stderr = stderr or sys.stderr
        # Session Token Accounting is on by default on the production MCP stdio
        # path: when no manager is injected we construct one so dispatches that
        # carry a `session_id` are accounted and persisted to the sessions table.
        self.session_manager = session_manager or SessionManager()
        self.tools = CognitiveToolsDispatcher(
            root_path=self.root_path,
            session_manager=self.session_manager,
        )

    def handle_message(self, message_str: str) -> str | None:
        """Process incoming JSON-RPC 2.0 message and return JSON-RPC response or None."""
        if not message_str or not message_str.strip():
            return None

        try:
            req: dict[str, Any] = json.loads(message_str)
        except (json.JSONDecodeError, ValueError) as err:
            return _json_error(None, -32700, f"Parse error: {err!s}")

        if not isinstance(req, dict):
            return _json_error(None, -32600, "Invalid Request: expected JSON object")

        req_id = req.get("id")
        # JSON-RPC 2.0: id MUST be a String, Number or Null. Bool, object and array are Invalid Request.
        if "id" in req and (
            isinstance(req_id, bool)
            or not isinstance(req_id, (str, int, float, type(None)))
            or (isinstance(req_id, float) and not math.isfinite(req_id))
        ):
            return _json_error(None, -32600, "Invalid Request: id must be a string, number or null")
        method = req.get("method", "")
        params = req.get("params", {})

        # JSON-RPC 2.0: a notification is a request with the id member ABSENT.
        # "id": null is a real request and must be answered with "id": null.
        if "id" not in req:
            if method == "notifications/initialized":
                self._log("Client completed MCP initialization.")
            return None

        # Standard JSON-RPC 2.0 / MCP Methods
        if method == "initialize":
            return _json_result(
                req_id,
                {
                    "protocolVersion": PROTOCOL_VERSION,
                    "capabilities": {"tools": {}},
                    "serverInfo": {
                        "name": "agent-system",
                        "version": __version__,
                    },
                },
            )

        elif method == "ping":
            return _json_result(req_id, {})

        elif method == "tools/list":
            return _json_result(req_id, {"tools": self.tools.get_tool_definitions()})

        elif method == "tools/call":
            # JSON-RPC 2.0: params MUST be an object (or array). This server only
            # supports named params, so a non-object `params` (string/list/number)
            # is an Invalid params error — never an uncaught AttributeError that
            # escapes the wire parser (fuzz-discovered crash).
            if not isinstance(params, dict):
                return _json_error(req_id, -32602, "Invalid params: expected a JSON object")
            tool_name = params.get("name", "")
            arguments = params.get("arguments", {})
            try:
                content_text = self._dispatch_with_correlation(tool_name, arguments)
                return _json_result(
                    req_id,
                    {"content": [{"type": "text", "text": content_text}], "isError": False},
                )
            except Exception as exc:
                # Mask before cutting, so that a cut secret cannot slip past the patterns.
                msg = redact.mask_text(str(exc))
                if len(msg) > 2000:
                    msg = f"{msg[:1500]}\n...[{len(msg) - 2000} characters cut]...\n{msg[-500:]}"
                return _json_result(
                    req_id,
                    {
                        "content": [
                            {"type": "text", "text": f"Error executing tool '{tool_name!s:.1000}': {msg}"}
                        ],
                        "isError": True,
                    },
                )

        else:
            return _json_error(req_id, -32601, f"Method not found: '{method}'")

    def run_stdio(self) -> None:
        """Main stdio loop reading JSON-RPC lines from stdin and writing to stdout."""
        if isinstance(self.stdout, io.TextIOWrapper):
            self.stdout.reconfigure(encoding="utf-8", line_buffering=True, newline="\n")

        self._log(f"agent-system MCP Server v{__version__} listening on stdio...")
        while True:
            try:
                line = self.stdin.readline()
                if not line:
                    break
                response = self.handle_message(line)
                if response:
                    self._write_response(response)
            except (KeyboardInterrupt, EOFError):
                break
            except Exception as e:
                self._log(f"Unexpected error in MCP stdio loop: {e}")

    def _dispatch_with_correlation(self, tool_name: str, arguments: dict[str, Any]) -> str:
        """Run tools.dispatch under a per-request correlation id (flag-gated, runtime-truth Slice 2)."""
        token: Token[str | None] | None = None
        if events.enabled():
            token = events.bind_correlation(events.new_correlation_id())
        try:
            return self.tools.dispatch(tool_name, arguments)
        except Exception as exc:
            # Flag off: bare re-raise, identical to baseline (45a05ef), incl. a raising __str__ (D15).
            if not events.enabled():
                raise
            try:
                text = str(exc)
            except Exception:
                text = f"<unformattable: {type(exc).__name__}>"
            events.emit(
                "tool_error",
                str(tool_name)[:_EVENT_FIELD_CAP],
                error=text[:_EVENT_FIELD_CAP],
                error_type=type(exc).__name__[:_EVENT_FIELD_CAP],
            )
            # Re-raise with the safe text: the caller's str(exc) must not raise. Same response text as before.
            raise RuntimeError(text) from exc
        finally:
            if token is not None:
                events.reset_correlation(token)

    def _write_response(self, response: str) -> None:
        """Write one JSON-RPC response line. A failed write is re-raised after the flag-gated event.

        The flag is read only on the failure path, so a successful write costs no ``events.enabled()`` call.
        """
        try:
            self.stdout.write(response + "\n")
            self.stdout.flush()
        except Exception as exc:
            if not events.enabled():
                raise
            token = events.bind_correlation(events.new_correlation_id())
            try:
                try:
                    text = str(exc)
                except Exception:
                    text = f"<unformattable: {type(exc).__name__}>"
                events.emit(
                    "stdio_write_failed",
                    "stdout write failed",
                    error=text[:_EVENT_FIELD_CAP],
                    error_type=type(exc).__name__[:_EVENT_FIELD_CAP],
                )
            finally:
                events.reset_correlation(token)
            raise

    def _log(self, message: str) -> None:
        """Log diagnostic messages exclusively to stderr to protect stdout JSON-RPC stream.

        Never raises: when stderr is also broken, the stdio loop must keep running (approved behavior change, Slice 4 F4).
        """
        try:
            self.stderr.write(f"[agent-system:mcp] {message}\n")
            self.stderr.flush()
        except (OSError, ValueError):
            pass
