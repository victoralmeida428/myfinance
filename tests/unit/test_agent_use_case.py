"""Unit tests for the tool-calling agent loop."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Mapping, Sequence
from datetime import UTC, date, datetime
from typing import Any

from myfinance.application.errors import ProviderError
from myfinance.application.ports import AssistantTurn
from myfinance.application.tools.registry import ToolDefinition, ToolRegistry
from myfinance.application.use_cases import AnswerQuestionUseCase
from myfinance.domain.models import ChatMessage, ToolCall

TODAY = date(2026, 10, 20)


class FixedClock:
    def today(self) -> date:
        return TODAY

    def now(self) -> datetime:
        return datetime(2026, 10, 20, 9, 0, tzinfo=UTC)


class ScriptedModel:
    """Replays a scripted list of turns and records what it was sent."""

    def __init__(self, turns: Sequence[AssistantTurn | Exception]) -> None:
        self._turns = list(turns)
        self.sent: list[list[ChatMessage]] = []
        self.tool_names: list[tuple[str, ...]] = []

    async def complete_with_tools(
        self,
        messages: Sequence[ChatMessage],
        tools: Sequence[ToolDefinition],
    ) -> AssistantTurn:
        self.sent.append(list(messages))
        self.tool_names.append(tuple(tool.name for tool in tools))
        if not self._turns:
            raise AssertionError("the loop asked for more turns than scripted")
        turn = self._turns.pop(0)
        if isinstance(turn, Exception):
            raise turn
        return turn


class SlowModel:
    async def complete_with_tools(
        self, messages: Sequence[ChatMessage], tools: Sequence[ToolDefinition]
    ) -> AssistantTurn:
        await asyncio.sleep(10)
        raise AssertionError("unreachable")


def consultar_tool(
    recorder: list[Mapping[str, Any]] | None = None,
    *,
    gate: asyncio.Event | None = None,
    started: list[str] | None = None,
) -> ToolDefinition:
    async def handler(arguments: Mapping[str, Any]) -> dict[str, Any]:
        if recorder is not None:
            recorder.append(dict(arguments))
        if started is not None:
            started.append(str(arguments.get("periodo")))
        if gate is not None:
            # Block until every sibling call has started, which only finishes
            # if the loop really runs them concurrently.
            gate.set() if len(started or []) >= 2 else None
            await asyncio.wait_for(gate.wait(), timeout=1)
        return {
            "periodo": arguments.get("periodo"),
            "total_cents": 1000,
            "total_formatado": "R$ 10,00",
        }

    return ToolDefinition(
        name="consultar_gastos",
        description="soma gastos",
        parameters={
            "type": "object",
            "properties": {"periodo": {"type": "string"}},
            "required": [],
        },
        handler=handler,
    )


def failing_tool(error: Exception) -> ToolDefinition:
    async def handler(_arguments: Mapping[str, Any]) -> dict[str, Any]:
        raise error

    return ToolDefinition(
        name="consultar_gastos",
        description="soma gastos",
        parameters={"type": "object", "properties": {}, "required": []},
        handler=handler,
    )


def build_agent(
    model: Any, tools: Sequence[ToolDefinition], **kwargs: Any
) -> AnswerQuestionUseCase:
    return AnswerQuestionUseCase(
        model, lambda: ToolRegistry(tools), FixedClock(), **kwargs
    )


def call(name: str, arguments: dict[str, Any], *, id: str) -> ToolCall:
    return ToolCall(id=id, name=name, arguments=arguments)


async def test_a_plain_answer_needs_no_tools() -> None:
    model = ScriptedModel([AssistantTurn(text="Oi! Como posso ajudar?")])
    agent = build_agent(model, [consultar_tool()])

    answer = await agent.execute("oi")

    assert answer is not None
    assert answer.text == "Oi! Como posso ajudar?"


async def test_one_tool_call_then_an_answer() -> None:
    received: list[Mapping[str, Any]] = []
    model = ScriptedModel(
        [
            AssistantTurn(
                text=None,
                tool_calls=(
                    call("consultar_gastos", {"periodo": "este mês"}, id="c1"),
                ),
            ),
            AssistantTurn(text="Você gastou R$ 10,00 neste mês."),
        ]
    )
    agent = build_agent(model, [consultar_tool(received)])

    answer = await agent.execute("quanto gastei este mês?")

    assert answer is not None
    assert answer.text == "Você gastou R$ 10,00 neste mês."
    assert received == [{"periodo": "este mês"}]


async def test_two_periods_are_compared_in_a_single_turn() -> None:
    """The case the deterministic router cannot express: two queries, one answer."""
    received: list[Mapping[str, Any]] = []
    model = ScriptedModel(
        [
            AssistantTurn(
                text=None,
                tool_calls=(
                    call("consultar_gastos", {"periodo": "setembro"}, id="c1"),
                    call("consultar_gastos", {"periodo": "outubro"}, id="c2"),
                ),
            ),
            AssistantTurn(text="Gastou o mesmo nos dois meses: R$ 10,00."),
        ]
    )
    agent = build_agent(model, [consultar_tool(received)])

    answer = await agent.execute("gastei mais em setembro ou outubro?")

    assert answer is not None
    assert [item["periodo"] for item in received] == ["setembro", "outubro"]


async def test_sibling_tool_calls_run_concurrently() -> None:
    started: list[str] = []
    gate = asyncio.Event()
    model = ScriptedModel(
        [
            AssistantTurn(
                text=None,
                tool_calls=(
                    call("consultar_gastos", {"periodo": "setembro"}, id="c1"),
                    call("consultar_gastos", {"periodo": "outubro"}, id="c2"),
                ),
            ),
            AssistantTurn(text="pronto"),
        ]
    )
    agent = build_agent(
        model, [consultar_tool(gate=gate, started=started)]
    )

    # Serial execution would deadlock on the gate and time out.
    answer = await agent.execute("compara")

    assert answer is not None
    assert len(started) == 2


async def test_each_tool_call_gets_one_ordered_reply() -> None:
    model = ScriptedModel(
        [
            AssistantTurn(
                text=None,
                tool_calls=(
                    call("consultar_gastos", {"periodo": "setembro"}, id="c1"),
                    call("consultar_gastos", {"periodo": "outubro"}, id="c2"),
                ),
            ),
            AssistantTurn(text="pronto"),
        ]
    )
    agent = build_agent(model, [consultar_tool()])

    await agent.execute("compara")

    # DeepSeek rejects a conversation whose tool replies do not immediately
    # follow their assistant turn, one per id and in order.
    second_request = model.sent[1]
    assistant = second_request[-3]
    assert assistant.role == "assistant"
    assert [item.id for item in assistant.tool_calls] == ["c1", "c2"]
    replies = second_request[-2:]
    assert [message.role for message in replies] == ["tool", "tool"]
    assert [message.tool_call_id for message in replies] == ["c1", "c2"]
    assert json.loads(replies[0].content)["periodo"] == "setembro"


async def test_a_rejected_argument_is_handed_back_so_the_model_can_retry() -> None:
    received: list[Mapping[str, Any]] = []
    model = ScriptedModel(
        [
            AssistantTurn(
                text=None,
                tool_calls=(call("inventada", {}, id="c1"),),
            ),
            AssistantTurn(
                text=None,
                tool_calls=(
                    call("consultar_gastos", {"periodo": "este mês"}, id="c2"),
                ),
            ),
            AssistantTurn(text="São R$ 10,00."),
        ]
    )
    agent = build_agent(model, [consultar_tool(received)])

    answer = await agent.execute("quanto gastei?")

    assert answer is not None
    assert answer.text == "São R$ 10,00."
    error_reply = model.sent[1][-1]
    assert error_reply.role == "tool"
    assert "Ferramenta desconhecida" in json.loads(error_reply.content)["erro"]
    assert received == [{"periodo": "este mês"}]


async def test_the_system_prompt_carries_today_and_the_categories() -> None:
    model = ScriptedModel([AssistantTurn(text="oi")])
    agent = build_agent(model, [consultar_tool()])

    await agent.execute("oi")

    system = model.sent[0][0]
    assert system.role == "system"
    assert "20/10/2026" in system.content
    assert "alimentacao" in system.content
    assert "Alimentação" in system.content


async def test_the_history_is_placed_between_the_prompt_and_the_question() -> None:
    model = ScriptedModel([AssistantTurn(text="oi")])
    agent = build_agent(model, [consultar_tool()])
    history = (
        ChatMessage(role="user", content="quanto gastei com uber?"),
        ChatMessage(role="assistant", content="R$ 40,00"),
    )

    await agent.execute("e com ifood?", history)

    roles = [message.role for message in model.sent[0]]
    assert roles == ["system", "user", "assistant", "user"]
    assert model.sent[0][-1].content == "e com ifood?"


async def test_the_step_budget_gives_up_instead_of_looping_forever() -> None:
    looping = AssistantTurn(
        text=None,
        tool_calls=(call("consultar_gastos", {"periodo": "este mês"}, id="c"),),
    )
    model = ScriptedModel([looping] * 3)
    agent = build_agent(model, [consultar_tool()], max_steps=3)

    assert await agent.execute("quanto gastei?") is None


async def test_a_provider_failure_falls_back_to_none() -> None:
    model = ScriptedModel([ProviderError("deepseek fora")])
    agent = build_agent(model, [consultar_tool()])

    assert await agent.execute("quanto gastei?") is None


async def test_an_empty_answer_falls_back_to_none() -> None:
    model = ScriptedModel([AssistantTurn(text="   ")])
    agent = build_agent(model, [consultar_tool()])

    assert await agent.execute("quanto gastei?") is None


async def test_a_turn_with_neither_text_nor_tools_falls_back_to_none() -> None:
    model = ScriptedModel([AssistantTurn(text=None)])
    agent = build_agent(model, [consultar_tool()])

    assert await agent.execute("quanto gastei?") is None


async def test_a_timeout_falls_back_to_none() -> None:
    agent = build_agent(SlowModel(), [consultar_tool()], timeout_seconds=0.01)

    assert await agent.execute("quanto gastei?") is None


async def test_a_bank_failure_is_not_swallowed_by_the_loop() -> None:
    """A provider outage must reach the caller, which explains it in pt-BR."""
    model = ScriptedModel(
        [
            AssistantTurn(
                text=None,
                tool_calls=(call("consultar_gastos", {}, id="c1"),),
            )
        ]
    )
    agent = build_agent(
        model, [failing_tool(ProviderError("o banco não respondeu"))]
    )

    assert await agent.execute("quanto gastei?") is None


async def test_a_fresh_registry_is_built_for_every_turn() -> None:
    built = 0

    def factory() -> ToolRegistry:
        nonlocal built
        built += 1
        return ToolRegistry([consultar_tool()])

    model = ScriptedModel(
        [AssistantTurn(text="um"), AssistantTurn(text="dois")]
    )
    agent = AnswerQuestionUseCase(model, factory, FixedClock())

    await agent.execute("oi")
    await agent.execute("oi de novo")

    assert built == 2


async def test_the_model_sees_the_whole_tool_surface() -> None:
    model = ScriptedModel([AssistantTurn(text="oi")])
    agent = build_agent(model, [consultar_tool()])

    await agent.execute("oi")

    assert model.tool_names == [("consultar_gastos",)]
