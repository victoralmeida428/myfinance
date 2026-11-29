"""DeepSeek adapter for chat completions, with and without tool calling."""

from __future__ import annotations

import json
import logging
import time
from collections.abc import Sequence
from typing import Any

import openai
from openai import AsyncOpenAI

from myfinance.application.errors import ProviderError
from myfinance.application.ports import AssistantTurn
from myfinance.application.tools.registry import ToolDefinition
from myfinance.config import Settings
from myfinance.domain.models import ChatMessage, ToolCall

__all__ = ["DeepSeekLanguageModel"]

_LOGGER = logging.getLogger(__name__)

_USER_AGENT = "myfinance/0.1.0"
_RATE_LIMIT_COOLDOWN_SECONDS = 60.0
# DeepSeek rarely answers 429 under load: it holds the connection open and
# slows down. Without a client timeout a stalled call would run past the
# Telegram handler's own budget instead of becoming a ProviderError.
_REQUEST_TIMEOUT_SECONDS = 60.0


class DeepSeekLanguageModel:
    """Language model backed by the DeepSeek API (OpenAI-compatible)."""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._client: AsyncOpenAI | None = None
        self._blocked_until = 0.0

    async def complete(self, messages: Sequence[ChatMessage]) -> str:
        response = await self._create(
            [message.as_dict() for message in messages],
            model=self._settings.deepseek_model,
        )
        return response.choices[0].message.content or ""

    async def complete_with_tools(
        self,
        messages: Sequence[ChatMessage],
        tools: Sequence[ToolDefinition],
    ) -> AssistantTurn:
        response = await self._create(
            [message.as_dict() for message in messages],
            model=self._settings.agent_model or self._settings.deepseek_model,
            tools=[
                {"type": "function", "function": tool.as_schema()}
                for tool in tools
            ],
        )
        choice = response.choices[0].message
        return AssistantTurn(
            text=choice.content or None,
            tool_calls=_decode_tool_calls(getattr(choice, "tool_calls", None)),
        )

    async def _create(
        self,
        messages: list[dict[str, Any]],
        *,
        model: str,
        tools: list[dict[str, Any]] | None = None,
    ) -> Any:
        if time.monotonic() < self._blocked_until:
            raise ProviderError("DeepSeek is rate limited; using local parsing.")
        extra: dict[str, Any] = {"tools": tools} if tools else {}
        try:
            client = self._get_client()
            return await client.chat.completions.create(
                model=model,
                messages=messages,
                **extra,
            )
        except openai.RateLimitError as exc:
            self._blocked_until = (
                time.monotonic() + _RATE_LIMIT_COOLDOWN_SECONDS
            )
            raise ProviderError("DeepSeek rate limit reached.") from exc
        except openai.OpenAIError as exc:
            raise ProviderError("DeepSeek inference request failed.") from exc

    def _get_client(self) -> AsyncOpenAI:
        if self._client is None:
            self._client = AsyncOpenAI(
                base_url=self._settings.deepseek_base_url.rstrip("/"),
                api_key=self._api_key(),
                default_headers={"User-Agent": _USER_AGENT},
                timeout=_REQUEST_TIMEOUT_SECONDS,
                max_retries=0,
            )
        return self._client

    def _api_key(self) -> str:
        secret = self._settings.deepseek_api_key
        if secret is None or not secret.get_secret_value():
            raise ProviderError(
                "Missing DEEPSEEK_API_KEY. Create one in the DeepSeek platform "
                "(https://platform.deepseek.com) and set it in your "
                "environment; never commit it or send it to the browser."
            )
        return secret.get_secret_value()


def _decode_tool_calls(raw: Any) -> tuple[ToolCall, ...]:
    """Decode the provider's tool calls, skipping any that are unusable.

    Malformed arguments are dropped rather than raised: the loop reacts to an
    empty turn by giving up, which is safer than crashing a chat reply.
    """
    if not raw:
        return ()
    calls: list[ToolCall] = []
    for item in raw:
        function = getattr(item, "function", None)
        if function is None or not getattr(function, "name", None):
            continue
        try:
            arguments = json.loads(function.arguments or "{}")
        except json.JSONDecodeError:
            _LOGGER.warning(
                "Discarding tool call %s with malformed arguments",
                function.name,
            )
            continue
        if not isinstance(arguments, dict):
            _LOGGER.warning(
                "Discarding tool call %s whose arguments are not an object",
                function.name,
            )
            continue
        calls.append(
            ToolCall(id=item.id, name=function.name, arguments=arguments)
        )
    return tuple(calls)
