"""Every advertised MCP tool has a handler whose declared return type is a known egress shape."""

from __future__ import annotations

import typing
from typing import Any

from agent_system.mcp.tools import TOOLS_SCHEMA, CognitiveToolsDispatcher

# Handlers return a pre-serialized JSON/text string, a list of memory rows, a
# plain dict, or a fixed-shape TypedDict (or a union of TypedDicts for handlers
# with an error branch). dispatch() shapes all of them into a str for egress.
_ALLOWED_RETURNS: set[object] = {str, list[dict[str, Any]], dict[str, Any]}


def _is_allowed(return_type: object) -> bool:
    if return_type in _ALLOWED_RETURNS or typing.is_typeddict(return_type):
        return True
    members = typing.get_args(return_type)
    return bool(members) and all(typing.is_typeddict(m) for m in members)


def test_every_schema_tool_has_handler_with_known_return_type() -> None:
    for tool in TOOLS_SCHEMA:
        name = tool["name"]
        handler = getattr(CognitiveToolsDispatcher, f"_tool_{name}", None)
        assert callable(handler), f"no _tool_{name} handler"
        return_type = typing.get_type_hints(handler)["return"]
        assert _is_allowed(return_type), f"{name} returns unexpected {return_type!r}"
