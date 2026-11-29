"""A declarative registry of tools an LLM may call.

The registry is the single source of truth for the tool surface: the agent loop
reads :meth:`ToolRegistry.definitions` to fill the provider's ``tools`` field,
and the MCP server renders the very same definitions over the protocol.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from myfinance.application.errors import ToolInvocationError

__all__ = ["ToolDefinition", "ToolRegistry"]

ToolHandler = Callable[[Mapping[str, Any]], Awaitable[dict[str, Any]]]


@dataclass(frozen=True, slots=True)
class ToolDefinition:
    """One callable tool: how to describe it and how to run it."""

    name: str
    description: str
    parameters: dict[str, Any]
    handler: ToolHandler

    def as_schema(self) -> dict[str, Any]:
        """Render the name, description and JSON Schema, without the handler."""
        return {
            "name": self.name,
            "description": self.description,
            "parameters": self.parameters,
        }


class ToolRegistry:
    """An immutable name-to-tool mapping that validates and runs invocations."""

    __slots__ = ("_tools",)

    def __init__(self, tools: Sequence[ToolDefinition]) -> None:
        by_name: dict[str, ToolDefinition] = {}
        for tool in tools:
            if tool.name in by_name:
                raise ValueError(f"Duplicate tool name: {tool.name}")
            by_name[tool.name] = tool
        self._tools = by_name

    def __len__(self) -> int:
        return len(self._tools)

    def __iter__(self) -> Iterator[ToolDefinition]:
        return iter(self._tools.values())

    def __contains__(self, name: object) -> bool:
        return name in self._tools

    def names(self) -> tuple[str, ...]:
        return tuple(self._tools)

    def definitions(self) -> tuple[ToolDefinition, ...]:
        """Return every tool, in registration order."""
        return tuple(self._tools.values())

    def get(self, name: str) -> ToolDefinition:
        """Return one tool, or raise ``ToolInvocationError`` when unknown."""
        tool = self._tools.get(name)
        if tool is None:
            known = ", ".join(self._tools) or "nenhuma"
            raise ToolInvocationError(
                f"Ferramenta desconhecida: {name}. Disponíveis: {known}."
            )
        return tool

    async def invoke(
        self, name: str, arguments: Mapping[str, Any] | None = None
    ) -> dict[str, Any]:
        """Validate the arguments against the schema and run the handler."""
        tool = self.get(name)
        validated = _validate(tool, arguments or {})
        return await tool.handler(validated)


def _validate(
    tool: ToolDefinition, arguments: Mapping[str, Any]
) -> dict[str, Any]:
    """Check required keys and reject unknown ones.

    Only the structural contract is enforced here; coercing a value to a date
    or an enum is the handler's business, because it owns the error message.
    """
    if not isinstance(arguments, Mapping):
        raise ToolInvocationError(
            f"Os argumentos de {tool.name} devem ser um objeto JSON."
        )

    properties = tool.parameters.get("properties", {})
    unknown = sorted(set(arguments) - set(properties))
    if unknown:
        accepted = ", ".join(properties) or "nenhum"
        raise ToolInvocationError(
            f"Argumento(s) não aceito(s) por {tool.name}: "
            f"{', '.join(unknown)}. Aceitos: {accepted}."
        )

    missing = sorted(
        name
        for name in tool.parameters.get("required", ())
        if arguments.get(name) is None
    )
    if missing:
        raise ToolInvocationError(
            f"Argumento(s) obrigatório(s) ausente(s) em {tool.name}: "
            f"{', '.join(missing)}."
        )
    return dict(arguments)
