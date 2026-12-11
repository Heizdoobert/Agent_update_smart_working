"""Every advertised MCP tool has a handler whose declared return type is a known egress shape."""

from __future__ import annotations

import typing
from typing import Any

from agent_system.mcp.tools import TOOLS_SCHEMA, CognitiveToolsDispatcher

# Handlers return either a pre-serialized JSON/text string, a list of memory rows,
# or a structured dict; dispatch() shapes all of them into a str for egress.
_ALLOWED_RETURNS: set[object] = {str, list[dict[str, Any]], dict[str, Any]}


def test_every_schema_tool_has_handler_with_known_return_type() -> None:
    for tool in TOOLS_SCHEMA:
        name = tool["name"]
        handler = getattr(CognitiveToolsDispatcher, f"_tool_{name}", None)
        assert callable(handler), f"no _tool_{name} handler"
        return_type = typing.get_type_hints(handler)["return"]
        assert return_type in _ALLOWED_RETURNS, f"{name} returns unexpected {return_type!r}"
