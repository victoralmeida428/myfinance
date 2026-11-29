"""The tool surface an LLM may call, shared by the agent and the MCP server.

Only the registry primitives are re-exported here. ``build_finance_tools``
stays importable from :mod:`myfinance.application.tools.finance` alone: it
depends on the ports, which in turn reference ``ToolDefinition``, so pulling it
in eagerly would close an import cycle.
"""

from myfinance.application.tools.registry import ToolDefinition, ToolRegistry

__all__ = ["ToolDefinition", "ToolRegistry"]
