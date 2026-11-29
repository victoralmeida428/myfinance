"""Unit tests for the DeepSeek adapter's tool-calling surface."""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from typing import Any

import httpx2
import pytest
from openai import AsyncOpenAI

from myfinance.application.errors import ProviderError
from myfinance.application.tools.registry import ToolDefinition
from myfinance.config import Settings
from myfinance.domain.models import ChatMessage, ToolCall
from myfinance.infrastructure.deepseek import DeepSeekLanguageModel

BASE_URL = "https://example.test/v1"


async def _handler(_arguments: Mapping[str, Any]) -> dict[str, Any]:
    return {}


TOOL = ToolDefinition(
    name="consultar_gastos",
    description="soma gastos",
    parameters={
        "type": "object",
        "properties": {"periodo": {"type": "string"}},
        "required": [],
    },
    handler=_handler,
)


def build_model(
    handler: Callable[[httpx2.Request], httpx2.Response],
) -> tuple[DeepSeekLanguageModel, list[dict[str, Any]]]:
    """Build a model on an in-memory transport that records request bodies."""
    bodies: list[dict[str, Any]] = []

    def recording_handler(request: httpx2.Request) -> httpx2.Response:
        bodies.append(json.loads(request.content))
        return handler(request)

    settings = Settings(
        _env_file=None,
        deepseek_api_key="test",
        deepseek_base_url=BASE_URL,
    )
    model = DeepSeekLanguageModel(settings)
    model._client = AsyncOpenAI(
        base_url=BASE_URL,
        api_key="test",
        http_client=httpx2.AsyncClient(
            transport=httpx2.MockTransport(recording_handler)
        ),
        max_retries=0,
    )
    return model, bodies


def completion(message: dict[str, Any]) -> httpx2.Response:
    return httpx2.Response(
        200,
        json={
            "id": "chatcmpl-test",
            "object": "chat.completion",
            "created": 0,
            "model": "deepseek-chat",
            "choices": [
                {"index": 0, "message": message, "finish_reason": "stop"}
            ],
        },
    )


def tool_call(name: str, arguments: str, *, id: str = "call_1") -> dict:
    return {
        "id": id,
        "type": "function",
        "function": {"name": name, "arguments": arguments},
    }


async def test_a_tool_call_is_decoded_with_its_arguments() -> None:
    model, _ = build_model(
        lambda _request: completion(
            {
                "role": "assistant",
                "content": None,
                "tool_calls": [
                    tool_call("consultar_gastos", '{"periodo": "este mês"}')
                ],
            }
        )
    )

    turn = await model.complete_with_tools(
        [ChatMessage(role="user", content="quanto gastei?")], [TOOL]
    )

    assert turn.text is None
    assert turn.tool_calls == (
        ToolCall(
            id="call_1",
            name="consultar_gastos",
            arguments={"periodo": "este mês"},
        ),
    )


async def test_several_tool_calls_keep_their_order() -> None:
    model, _ = build_model(
        lambda _request: completion(
            {
                "role": "assistant",
                "content": None,
                "tool_calls": [
                    tool_call("consultar_gastos", '{"periodo": "setembro"}', id="a"),
                    tool_call("consultar_gastos", '{"periodo": "outubro"}', id="b"),
                ],
            }
        )
    )

    turn = await model.complete_with_tools(
        [ChatMessage(role="user", content="compara")], [TOOL]
    )

    assert [call.id for call in turn.tool_calls] == ["a", "b"]


async def test_plain_text_comes_back_without_tool_calls() -> None:
    model, _ = build_model(
        lambda _request: completion(
            {"role": "assistant", "content": "Você gastou R$ 10,00."}
        )
    )

    turn = await model.complete_with_tools(
        [ChatMessage(role="user", content="quanto gastei?")], [TOOL]
    )

    assert turn.text == "Você gastou R$ 10,00."
    assert turn.tool_calls == ()


async def test_malformed_arguments_are_discarded_not_raised() -> None:
    model, _ = build_model(
        lambda _request: completion(
            {
                "role": "assistant",
                "content": None,
                "tool_calls": [tool_call("consultar_gastos", "{nao e json")],
            }
        )
    )

    turn = await model.complete_with_tools(
        [ChatMessage(role="user", content="quanto gastei?")], [TOOL]
    )

    assert turn.tool_calls == ()


async def test_arguments_that_are_not_an_object_are_discarded() -> None:
    model, _ = build_model(
        lambda _request: completion(
            {
                "role": "assistant",
                "content": None,
                "tool_calls": [tool_call("consultar_gastos", '"este mês"')],
            }
        )
    )

    turn = await model.complete_with_tools(
        [ChatMessage(role="user", content="quanto gastei?")], [TOOL]
    )

    assert turn.tool_calls == ()


async def test_the_tool_schemas_are_sent_in_the_openai_shape() -> None:
    model, bodies = build_model(
        lambda _request: completion(
            {"role": "assistant", "content": "pronto"}
        )
    )

    await model.complete_with_tools(
        [ChatMessage(role="user", content="oi")], [TOOL]
    )

    assert bodies[0]["tools"] == [
        {
            "type": "function",
            "function": {
                "name": "consultar_gastos",
                "description": "soma gastos",
                "parameters": TOOL.parameters,
            },
        }
    ]


async def test_a_plain_completion_sends_no_tools_field() -> None:
    model, bodies = build_model(
        lambda _request: completion({"role": "assistant", "content": "ok"})
    )

    assert await model.complete([ChatMessage(role="user", content="oi")]) == "ok"
    assert "tools" not in bodies[0]


async def test_tool_messages_round_trip_through_the_wire_format() -> None:
    model, bodies = build_model(
        lambda _request: completion({"role": "assistant", "content": "ok"})
    )
    messages = [
        ChatMessage(role="user", content="compara"),
        ChatMessage(
            role="assistant",
            content="",
            tool_calls=(
                ToolCall(
                    id="a",
                    name="consultar_gastos",
                    arguments={"periodo": "setembro"},
                ),
            ),
        ),
        ChatMessage(role="tool", content='{"total_cents": 1000}', tool_call_id="a"),
    ]

    await model.complete_with_tools(messages, [TOOL])

    sent = bodies[0]["messages"]
    assert sent[0] == {"role": "user", "content": "compara"}
    assert sent[1]["tool_calls"][0]["function"]["arguments"] == (
        '{"periodo": "setembro"}'
    )
    assert sent[2] == {
        "role": "tool",
        "content": '{"total_cents": 1000}',
        "tool_call_id": "a",
    }


async def test_the_agent_model_overrides_the_default_for_tool_calls() -> None:
    settings = Settings(
        _env_file=None,
        deepseek_api_key="test",
        deepseek_base_url=BASE_URL,
        deepseek_model="deepseek-chat",
        agent_model="deepseek-outro",
    )
    model, bodies = build_model(
        lambda _request: completion({"role": "assistant", "content": "ok"})
    )
    model._settings = settings

    await model.complete_with_tools(
        [ChatMessage(role="user", content="oi")], [TOOL]
    )
    await model.complete([ChatMessage(role="user", content="oi")])

    assert bodies[0]["model"] == "deepseek-outro"
    assert bodies[1]["model"] == "deepseek-chat"


async def test_the_client_carries_an_explicit_request_timeout() -> None:
    settings = Settings(
        _env_file=None, deepseek_api_key="test", deepseek_base_url=BASE_URL
    )

    client = DeepSeekLanguageModel(settings)._get_client()

    assert client.timeout == 60.0
    assert client.max_retries == 0


async def test_a_missing_key_is_reported_before_any_request() -> None:
    model = DeepSeekLanguageModel(Settings(_env_file=None, deepseek_api_key=None))

    with pytest.raises(ProviderError, match="DEEPSEEK_API_KEY"):
        await model.complete([ChatMessage(role="user", content="oi")])


async def test_tool_calling_honours_the_rate_limit_circuit_breaker() -> None:
    calls = {"count": 0}

    def rate_limited(_request: httpx2.Request) -> httpx2.Response:
        calls["count"] += 1
        return httpx2.Response(
            429,
            json={
                "error": {
                    "message": "rate limited",
                    "type": "rate_limit_error",
                    "code": "rate_limit",
                }
            },
        )

    model, _ = build_model(rate_limited)
    messages = [ChatMessage(role="user", content="oi")]

    with pytest.raises(ProviderError):
        await model.complete_with_tools(messages, [TOOL])
    with pytest.raises(ProviderError):
        await model.complete_with_tools(messages, [TOOL])

    assert calls["count"] == 1
