"""Unit tests for the MCP server built over the finance tool registry."""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any

import anyio
from mcp import ClientSession
from mcp.server.models import InitializationOptions
from mcp.shared.memory import create_client_server_memory_streams

from myfinance.application.errors import ProviderError
from myfinance.application.tools.registry import ToolDefinition, ToolRegistry
from myfinance.presentation.mcp.server import build_mcp_server


def build_registry(*, error: Exception | None = None) -> ToolRegistry:
    async def handler(arguments: Mapping[str, Any]) -> dict[str, Any]:
        if error is not None:
            raise error
        return {
            "total_cents": 1000,
            "total_formatado": "R$ 10,00",
            "periodo": arguments.get("periodo"),
        }

    return ToolRegistry(
        [
            ToolDefinition(
                name="consultar_gastos",
                description="soma gastos",
                parameters={
                    "type": "object",
                    "properties": {"periodo": {"type": "string"}},
                    "required": [],
                },
                handler=handler,
            ),
            ToolDefinition(
                name="resumo_periodo",
                description="resume o período",
                parameters={"type": "object", "properties": {}, "required": []},
                handler=handler,
            ),
        ]
    )


class Client:
    """Runs the server on in-memory streams and talks to it as a real client."""

    def __init__(self, registry: ToolRegistry) -> None:
        self._registry = registry

    async def __aenter__(self) -> ClientSession:
        server = build_mcp_server(self._registry)
        options = InitializationOptions(
            server_name="myfinance",
            server_version="0.1.0",
            capabilities=server.get_capabilities(None, {}),
        )
        self._streams = create_client_server_memory_streams()
        (client_read, client_write), (
            server_read,
            server_write,
        ) = await self._streams.__aenter__()
        self._group = anyio.create_task_group()
        await self._group.__aenter__()
        self._group.start_soon(
            lambda: server.run(
                server_read, server_write, options, raise_exceptions=True
            )
        )
        self._session = ClientSession(client_read, client_write)
        session = await self._session.__aenter__()
        await session.initialize()
        return session

    async def __aexit__(self, *exc: object) -> None:
        await self._session.__aexit__(None, None, None)
        self._group.cancel_scope.cancel()
        await self._group.__aexit__(None, None, None)
        await self._streams.__aexit__(None, None, None)


async def test_list_tools_exposes_the_whole_registry() -> None:
    async with Client(build_registry()) as session:
        result = await session.list_tools()

    assert [tool.name for tool in result.tools] == [
        "consultar_gastos",
        "resumo_periodo",
    ]
    assert result.tools[0].description == "soma gastos"
    assert result.tools[0].input_schema["properties"] == {
        "periodo": {"type": "string"}
    }


async def test_call_tool_returns_the_payload_as_json() -> None:
    async with Client(build_registry()) as session:
        result = await session.call_tool(
            "consultar_gastos", {"periodo": "este mês"}
        )

    assert result.is_error is False
    payload = json.loads(result.content[0].text)
    assert payload["total_formatado"] == "R$ 10,00"
    assert payload["periodo"] == "este mês"
    assert result.structured_content == payload


async def test_an_unknown_tool_is_a_tool_error_not_a_crash() -> None:
    async with Client(build_registry()) as session:
        result = await session.call_tool("inventada", {})

    assert result.is_error is True
    assert "Ferramenta desconhecida" in result.content[0].text


async def test_a_rejected_argument_is_a_tool_error() -> None:
    async with Client(build_registry()) as session:
        result = await session.call_tool("consultar_gastos", {"inventado": 1})

    assert result.is_error is True
    assert "inventado" in result.content[0].text


async def test_a_provider_failure_is_a_tool_error() -> None:
    registry = build_registry(error=ProviderError("o banco não respondeu"))

    async with Client(registry) as session:
        result = await session.call_tool("consultar_gastos", {})

    assert result.is_error is True
    assert "banco" in result.content[0].text


async def test_the_registry_builds_without_an_llm_key(tmp_path) -> None:
    """The model lives in the MCP client, so no provider key is needed here."""
    from uuid import uuid4

    from myfinance.config import Settings
    from myfinance.presentation.telegram.composition import (
        build_finance_registry,
    )

    settings = Settings(
        _env_file=None,
        database_path=tmp_path / "mcp.db",
        deepseek_api_key=None,
        pluggy_client_id=uuid4(),
        pluggy_client_secret="secret",
    )

    registry = build_finance_registry(settings)

    assert "consultar_gastos" in registry
    assert "titular_conta" in registry
