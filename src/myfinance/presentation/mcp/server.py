"""An MCP server that exposes the finance tool registry.

The registry is the same object the Telegram agent drives, so a tool added in
``application/tools/finance.py`` shows up here with no extra wiring. No
language model is involved: the model lives in whichever MCP client connects.
"""

from __future__ import annotations

import json
import logging
from typing import Any

import mcp.types as types
from mcp.server.lowlevel import Server
from mcp.server.models import InitializationOptions

from myfinance.application.errors import ApplicationError, ProviderError
from myfinance.application.tools.registry import ToolRegistry

__all__ = ["build_mcp_server", "run_stdio"]

_LOGGER = logging.getLogger(__name__)

_SERVER_NAME = "myfinance"
_INSTRUCTIONS = (
    "Consultas às finanças pessoais de uma única conta: gastos por período, "
    "resumos por categoria, lançamentos, planos de economia e dados dos "
    "bancos conectados. Os valores vêm em centavos e também já formatados em "
    "reais; use os campos formatados ao citar um número e nunca refaça as "
    "contas."
)


def build_mcp_server(registry: ToolRegistry) -> Server[object]:
    """Build the MCP server that serves ``registry``."""

    async def on_list_tools(
        _context: Any, _params: Any
    ) -> types.ListToolsResult:
        return types.ListToolsResult(
            tools=[
                types.Tool(
                    name=tool.name,
                    description=tool.description,
                    inputSchema=tool.parameters,
                )
                for tool in registry.definitions()
            ]
        )

    async def on_call_tool(
        _context: Any, params: types.CallToolRequestParams
    ) -> types.CallToolResult:
        try:
            payload = await registry.invoke(params.name, params.arguments or {})
        except (ApplicationError, ProviderError) as exc:
            # Surfaced as a tool error, not a protocol error: the client's model
            # can read it and retry with different arguments.
            _LOGGER.info("Tool %s failed: %s", params.name, exc)
            return types.CallToolResult(
                content=[types.TextContent(type="text", text=str(exc))],
                is_error=True,
            )
        return types.CallToolResult(
            content=[
                types.TextContent(
                    type="text",
                    text=json.dumps(payload, ensure_ascii=False, default=str),
                )
            ],
            structured_content=payload,
        )

    return Server(
        _SERVER_NAME,
        version="0.1.0",
        instructions=_INSTRUCTIONS,
        on_list_tools=on_list_tools,
        on_call_tool=on_call_tool,
    )


async def run_stdio(registry: ToolRegistry) -> None:
    """Serve the registry over stdio, the transport MCP clients launch."""
    from mcp.server.stdio import stdio_server

    server = build_mcp_server(registry)
    options = InitializationOptions(
        server_name=_SERVER_NAME,
        server_version="0.1.0",
        capabilities=server.get_capabilities(
            notification_options=None, experimental_capabilities={}
        ),
        instructions=_INSTRUCTIONS,
    )
    async with stdio_server() as (read_stream, write_stream):
        await server.run(read_stream, write_stream, options)
