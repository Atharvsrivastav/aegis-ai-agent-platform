"""Built-in tool registry with strict argument schemas."""

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel

from app.tools.builtins import (
    EchoArgs,
    SafeMathArgs,
    TextStatsArgs,
    UtcNowArgs,
    run_echo,
    run_safe_math,
    run_text_stats,
    run_utc_now,
)


@dataclass(frozen=True, slots=True)
class ToolSpec:
    """Registered tool definition and handler."""

    name: str
    description: str
    args_schema: type[BaseModel]
    handler: Callable[[Any], dict[str, Any]]


class ToolRegistry:
    """Immutable-at-runtime catalog of approved built-in tools."""

    def __init__(self, specs: list[ToolSpec]) -> None:
        self._tools: dict[str, ToolSpec] = {spec.name: spec for spec in specs}

    def get(self, name: str) -> ToolSpec | None:
        """Return ToolSpec by name, or None if not registered."""
        return self._tools.get(name)

    def has_tool(self, name: str) -> bool:
        """Check whether a tool name is registered."""
        return name in self._tools

    def list_specs(self) -> list[ToolSpec]:
        """Return all registered ToolSpecs sorted by name."""
        return [self._tools[name] for name in sorted(self._tools)]


DEFAULT_TOOL_REGISTRY = ToolRegistry(
    [
        ToolSpec(
            name="echo",
            description="Echoes a bounded text message back to the agent.",
            args_schema=EchoArgs,
            handler=run_echo,
        ),
        ToolSpec(
            name="utc_now",
            description="Returns the current UTC ISO-8601 timestamp.",
            args_schema=UtcNowArgs,
            handler=run_utc_now,
        ),
        ToolSpec(
            name="text_stats",
            description="Computes character, word, and line counts for text.",
            args_schema=TextStatsArgs,
            handler=run_text_stats,
        ),
        ToolSpec(
            name="safe_math",
            description="Safely evaluates basic arithmetic (+, -, *, /) via AST.",
            args_schema=SafeMathArgs,
            handler=run_safe_math,
        ),
    ]
)
