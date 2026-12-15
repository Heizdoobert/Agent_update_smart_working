"""Domain handler mixins for the MCP cognitive tools dispatcher.

Each mixin implements ``_tool_<name>`` methods for one domain; the dispatcher in
``agent_system.mcp.tools`` composes them and resolves tools by name.
"""

from agent_system.mcp.handlers.context import ContextHandlers
from agent_system.mcp.handlers.flow import FlowHandlers
from agent_system.mcp.handlers.memory import MemoryHandlers
from agent_system.mcp.handlers.project import ProjectHandlers
from agent_system.mcp.handlers.reasoning import ReasoningHandlers
from agent_system.mcp.handlers.reflection import ReflectionHandlers

__all__ = [
    "ContextHandlers",
    "FlowHandlers",
    "MemoryHandlers",
    "ProjectHandlers",
    "ReasoningHandlers",
    "ReflectionHandlers",
]
