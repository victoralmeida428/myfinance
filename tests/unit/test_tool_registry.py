"""Unit tests for the tool registry: schemas, lookup and argument checking."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import pytest

from myfinance.application.errors import ToolInvocationError
from myfinance.application.tools.registry import ToolDefinition, ToolRegistry


def build_tool(
    name: str = "consultar",
    *,
    required: list[str] | None = None,
) -> ToolDefinition:
    async def handler(arguments: Mapping[str, Any]) -> dict[str, Any]:
        return {"recebido": dict(arguments)}

    return ToolDefinition(
        name=name,
        description="descrição",
        parameters={
            "type": "object",
            "properties": {
                "categoria": {"type": "string"},
                "periodo": {"type": "string"},
            },
            "required": required or [],
        },
        handler=handler,
    )


def test_definitions_keep_registration_order() -> None:
    registry = ToolRegistry([build_tool("a"), build_tool("b")])

    assert registry.names() == ("a", "b")
    assert [tool.name for tool in registry.definitions()] == ["a", "b"]
    assert len(registry) == 2
    assert "a" in registry


def test_as_schema_omits_the_handler() -> None:
    schema = build_tool().as_schema()

    assert set(schema) == {"name", "description", "parameters"}


def test_duplicate_names_are_rejected_at_build_time() -> None:
    with pytest.raises(ValueError, match="Duplicate tool name"):
        ToolRegistry([build_tool("a"), build_tool("a")])


async def test_invoke_passes_the_arguments_through() -> None:
    registry = ToolRegistry([build_tool()])

    result = await registry.invoke("consultar", {"categoria": "lazer"})

    assert result == {"recebido": {"categoria": "lazer"}}


async def test_invoke_without_arguments_is_allowed() -> None:
    registry = ToolRegistry([build_tool()])

    assert await registry.invoke("consultar") == {"recebido": {}}


async def test_unknown_tool_lists_the_available_ones() -> None:
    registry = ToolRegistry([build_tool("a"), build_tool("b")])

    with pytest.raises(ToolInvocationError) as error:
        await registry.invoke("c", {})

    assert "Disponíveis: a, b" in str(error.value)


async def test_unknown_argument_names_the_accepted_ones() -> None:
    registry = ToolRegistry([build_tool()])

    with pytest.raises(ToolInvocationError) as error:
        await registry.invoke("consultar", {"inventado": 1})

    message = str(error.value)
    assert "inventado" in message
    assert "categoria, periodo" in message


async def test_missing_required_argument_is_reported() -> None:
    registry = ToolRegistry([build_tool(required=["categoria"])])

    with pytest.raises(ToolInvocationError, match="categoria"):
        await registry.invoke("consultar", {"periodo": "este mês"})


async def test_a_required_argument_sent_as_null_counts_as_missing() -> None:
    registry = ToolRegistry([build_tool(required=["categoria"])])

    with pytest.raises(ToolInvocationError, match="categoria"):
        await registry.invoke("consultar", {"categoria": None})


async def test_non_object_arguments_are_rejected() -> None:
    registry = ToolRegistry([build_tool()])

    with pytest.raises(ToolInvocationError, match="objeto JSON"):
        await registry.invoke("consultar", ["lazer"])  # type: ignore[arg-type]
