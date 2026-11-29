"""The agent is additive: when it abstains, the old path answers unchanged."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, date, datetime

from myfinance.application.dto import (
    AgentAnswer,
    HelpMessage,
    IncomeMessage,
    NeedsClarification,
    SpendingAnswerMessage,
)
from myfinance.application.intents import MessageIntent, RoutingDecision
from myfinance.application.tools.registry import ToolDefinition, ToolRegistry
from myfinance.application.use_cases import (
    AnswerQuestionUseCase,
    HandleConversationMessageUseCase,
)
from myfinance.domain.banking import BankingIntent
from myfinance.domain.models import ChatMessage
from myfinance.presentation.telegram.formatting import format_reply

TODAY = date(2026, 10, 20)


class FixedClock:
    def today(self) -> date:
        return TODAY

    def now(self) -> datetime:
        return datetime(2026, 10, 20, 9, 0, tzinfo=UTC)


class FakeRouter:
    def __init__(self, decision: RoutingDecision) -> None:
        self._decision = decision

    async def route(self, text: str) -> RoutingDecision:
        return self._decision


class FakeBanking:
    def __init__(self, answer: object = None) -> None:
        self._answer = answer
        self.calls: list[tuple[str, BankingIntent | None]] = []

    async def execute(self, text: str, *, intent: BankingIntent | None = None):
        self.calls.append((text, intent))
        return self._answer


class FakeMessages:
    def __init__(self, result: object | None = None) -> None:
        self._result = result or NeedsClarification("caminho determinístico")
        self.calls: list[str] = []

    async def execute(self, text: str, decision: RoutingDecision | None = None):
        self.calls.append(text)
        return self._result


class AbstainingModel:
    """A model that never answers, which is how the agent decides to abstain."""

    def __init__(self) -> None:
        self.calls = 0

    async def complete_with_tools(self, messages, tools):
        from myfinance.application.ports import AssistantTurn

        self.calls += 1
        return AssistantTurn(text=None)


class AnsweringModel:
    def __init__(self, text: str) -> None:
        self._text = text
        self.histories: list[int] = []

    async def complete_with_tools(self, messages, tools):
        from myfinance.application.ports import AssistantTurn

        self.histories.append(len(messages))
        return AssistantTurn(text=self._text)


async def noop_handler(_arguments) -> dict:
    return {}


def build_agent(model: object) -> AnswerQuestionUseCase:
    registry = ToolRegistry(
        [
            ToolDefinition(
                name="consultar_gastos",
                description="soma gastos",
                parameters={"type": "object", "properties": {}, "required": []},
                handler=noop_handler,
            )
        ]
    )
    return AnswerQuestionUseCase(model, lambda: registry, FixedClock())


def spending_answer() -> SpendingAnswerMessage:
    return SpendingAnswerMessage(
        start=date(2026, 10, 1),
        end=TODAY,
        label="uber",
        total_cents=4000,
        count=2,
        category=None,
        keywords=("uber",),
    )


async def test_an_abstaining_agent_yields_the_deterministic_answer() -> None:
    answer = spending_answer()
    messages = FakeMessages(answer)
    model = AbstainingModel()
    use_case = HandleConversationMessageUseCase(
        FakeRouter(RoutingDecision(intent=MessageIntent.SPENDING_SEARCH)),
        FakeBanking(),
        messages,
        build_agent(model),
    )

    reply = await use_case.execute("quanto gastei com uber?")

    assert model.calls == 1
    assert reply is answer
    assert messages.calls == ["quanto gastei com uber?"]


async def test_the_rendered_text_is_identical_with_and_without_the_agent() -> None:
    answer = spending_answer()
    router = FakeRouter(RoutingDecision(intent=MessageIntent.SPENDING_SEARCH))

    without_agent = await HandleConversationMessageUseCase(
        router, FakeBanking(), FakeMessages(answer)
    ).execute("quanto gastei com uber?")
    with_abstaining_agent = await HandleConversationMessageUseCase(
        router,
        FakeBanking(),
        FakeMessages(answer),
        build_agent(AbstainingModel()),
    ).execute("quanto gastei com uber?")

    assert format_reply(without_agent) == format_reply(with_abstaining_agent)


async def test_an_answering_agent_short_circuits_the_old_path() -> None:
    messages = FakeMessages(spending_answer())
    use_case = HandleConversationMessageUseCase(
        FakeRouter(RoutingDecision(intent=MessageIntent.SPENDING_SEARCH)),
        FakeBanking(),
        messages,
        build_agent(AnsweringModel("Você gastou R$ 40,00 com Uber.")),
    )

    reply = await use_case.execute("quanto gastei com uber?")

    assert reply == AgentAnswer(text="Você gastou R$ 40,00 com Uber.")
    assert format_reply(reply) == "Você gastou R$ 40,00 com Uber."
    assert messages.calls == []


async def test_a_registration_never_reaches_the_agent() -> None:
    model = AbstainingModel()
    messages = FakeMessages()
    use_case = HandleConversationMessageUseCase(
        FakeRouter(RoutingDecision(intent=MessageIntent.REGISTER)),
        FakeBanking(),
        messages,
        build_agent(model),
    )

    await use_case.execute("almoço hoje 45")

    assert model.calls == 0
    assert messages.calls == ["almoço hoje 45"]


async def test_help_and_income_never_reach_the_agent() -> None:
    for intent, result in (
        (MessageIntent.HELP, HelpMessage()),
        (MessageIntent.INCOME, IncomeMessage()),
    ):
        model = AbstainingModel()
        use_case = HandleConversationMessageUseCase(
            FakeRouter(RoutingDecision(intent=intent)),
            FakeBanking(),
            FakeMessages(result),
            build_agent(model),
        )

        assert await use_case.execute("me ajuda") is result
        assert model.calls == 0


async def test_a_banking_question_goes_to_the_agent_first() -> None:
    banking = FakeBanking()
    use_case = HandleConversationMessageUseCase(
        FakeRouter(
            RoutingDecision(
                intent=MessageIntent.BANKING,
                banking_intent=BankingIntent.ACCOUNTS,
            )
        ),
        banking,
        FakeMessages(),
        build_agent(AnsweringModel("Seu saldo é R$ 100,00.")),
    )

    reply = await use_case.execute("qual meu saldo?")

    assert reply == AgentAnswer(text="Seu saldo é R$ 100,00.")
    assert banking.calls == []


async def test_an_abstaining_agent_still_lets_banking_answer() -> None:
    from myfinance.application.dto import AccountsAnswer

    expected = AccountsAnswer(accounts=())
    banking = FakeBanking(expected)
    use_case = HandleConversationMessageUseCase(
        FakeRouter(
            RoutingDecision(
                intent=MessageIntent.BANKING,
                banking_intent=BankingIntent.ACCOUNTS,
            )
        ),
        banking,
        FakeMessages(),
        build_agent(AbstainingModel()),
    )

    assert await use_case.execute("qual meu saldo?") is expected
    assert banking.calls == [("qual meu saldo?", BankingIntent.ACCOUNTS)]


async def test_the_history_reaches_the_agent() -> None:
    model = AnsweringModel("Com iFood foram R$ 30,00.")
    use_case = HandleConversationMessageUseCase(
        FakeRouter(RoutingDecision(intent=MessageIntent.SPENDING_SEARCH)),
        FakeBanking(),
        FakeMessages(),
        build_agent(model),
    )
    history: Sequence[ChatMessage] = (
        ChatMessage(role="user", content="quanto gastei com uber?"),
        ChatMessage(role="assistant", content="R$ 40,00"),
    )

    await use_case.execute("e com ifood?", history)

    # system + 2 history + user
    assert model.histories == [4]


async def test_without_an_agent_the_use_case_behaves_exactly_as_before() -> None:
    answer = spending_answer()
    messages = FakeMessages(answer)
    use_case = HandleConversationMessageUseCase(
        FakeRouter(RoutingDecision(intent=MessageIntent.SPENDING_SEARCH)),
        FakeBanking(),
        messages,
    )

    assert await use_case.execute("quanto gastei com uber?") is answer
    assert messages.calls == ["quanto gastei com uber?"]
