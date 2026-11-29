"""Unit tests for the finance tools exposed to the LLM and to MCP."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, date, datetime
from uuid import uuid4

import pytest

from myfinance.application.dto import SpendingQuery
from myfinance.application.errors import ToolInvocationError
from myfinance.application.tools.finance import ITEM_LIMIT, build_finance_tools
from myfinance.application.use_cases import (
    GetPeriodDetailsUseCase,
    GetPeriodSummaryUseCase,
    GetSpendingPlanUseCase,
    GetTopSpendingMonthUseCase,
    SearchSpendingUseCase,
)
from myfinance.domain.banking import BankExpense
from myfinance.domain.categories import Category
from myfinance.domain.entries import Entry, EntryKind
from myfinance.domain.money import Money, format_brl
from myfinance.infrastructure.parsing.dates import PortugueseDateResolver
from myfinance.infrastructure.parsing.references import (
    PortugueseDateReferenceExtractor,
)

TODAY = date(2026, 10, 20)
CREATED_AT = datetime(2026, 10, 20, 9, 0, tzinfo=UTC)


class FixedClock:
    def today(self) -> date:
        return TODAY

    def now(self) -> datetime:
        return CREATED_AT


class InMemoryEntryRepository:
    def __init__(self, entries: Sequence[Entry] = ()) -> None:
        self.entries = list(entries)

    async def add(self, entry: Entry) -> None:
        self.entries.append(entry)

    async def list_by_day(self, day: date) -> tuple[Entry, ...]:
        return tuple(entry for entry in self.entries if entry.day == day)

    async def list_between(self, start: date, end: date) -> tuple[Entry, ...]:
        return tuple(
            entry for entry in self.entries if start <= entry.day <= end
        )


class FakeBankExpenses:
    def __init__(self, expenses: Sequence[BankExpense] = ()) -> None:
        self._expenses = tuple(expenses)
        self.calls: list[tuple[date, date]] = []

    async def expenses(self, start: date, end: date) -> tuple[BankExpense, ...]:
        self.calls.append((start, end))
        return tuple(
            expense for expense in self._expenses if start <= expense.day <= end
        )


class PassthroughParser:
    """A spending parser that is never reached: the tools pass filters directly."""

    async def parse(self, text: str, *, today: date) -> SpendingQuery | None:
        raise AssertionError("the tools must not parse free-form text")


def expense(
    day: date,
    description: str,
    cents: int,
    category: Category = Category.ALIMENTACAO,
) -> BankExpense:
    return BankExpense(
        id=uuid4(),
        day=day,
        description=description,
        amount_cents=cents,
        category=category,
        institution="Banco",
    )


def entry(
    day: date,
    description: str,
    cents: int,
    *,
    kind: EntryKind = EntryKind.EXPENSE,
    category: Category = Category.LAZER,
) -> Entry:
    return Entry(
        id=uuid4(),
        kind=kind,
        day=day,
        amount=Money(cents),
        description=description,
        category=category,
        created_at=CREATED_AT,
    )


def build_registry(
    *,
    entries: Sequence[Entry] = (),
    bank: Sequence[BankExpense] = (),
    bank_expenses: FakeBankExpenses | None = None,
):
    repository = InMemoryEntryRepository(entries)
    provider = bank_expenses or FakeBankExpenses(bank)
    clock = FixedClock()
    references = PortugueseDateReferenceExtractor()
    resolver = PortugueseDateResolver()
    return build_finance_tools(
        clock=clock,
        spending_search=SearchSpendingUseCase(
            repository, provider, clock, references, resolver, PassthroughParser()
        ),
        period_summary=GetPeriodSummaryUseCase(repository, clock, provider),
        period_details=GetPeriodDetailsUseCase(
            repository, provider, clock, references, resolver
        ),
        spending_plan=GetSpendingPlanUseCase(repository, provider, clock),
        top_month=GetTopSpendingMonthUseCase(repository, provider, clock),
    )


# --- consultar_gastos -------------------------------------------------------


async def test_consultar_gastos_sums_by_keyword() -> None:
    registry = build_registry(
        bank=[
            expense(date(2026, 10, 3), "UBER TRIP", 2500),
            expense(date(2026, 10, 9), "UBER TRIP", 1500),
            expense(date(2026, 10, 9), "PADARIA", 900),
        ]
    )

    result = await registry.invoke("consultar_gastos", {"termos": ["uber"]})

    assert result["total_cents"] == 4000
    assert result["total_formatado"] == "R$ 40,00"
    assert result["quantidade"] == 2
    assert result["rotulo"] == "uber"


async def test_consultar_gastos_sums_by_category() -> None:
    registry = build_registry(
        bank=[
            expense(date(2026, 10, 3), "PADARIA", 1000, Category.ALIMENTACAO),
            expense(date(2026, 10, 4), "CINEMA", 5000, Category.LAZER),
        ]
    )

    result = await registry.invoke(
        "consultar_gastos", {"categoria": "alimentacao"}
    )

    assert result["total_cents"] == 1000
    assert result["rotulo"] == "Alimentação"


async def test_consultar_gastos_accepts_an_explicit_iso_window() -> None:
    registry = build_registry(
        bank=[
            expense(date(2026, 9, 10), "UBER", 1000),
            expense(date(2026, 10, 10), "UBER", 2000),
        ]
    )

    result = await registry.invoke(
        "consultar_gastos",
        {"termos": ["uber"], "inicio": "2026-09-01", "fim": "2026-09-30"},
    )

    assert result == {
        "inicio": "2026-09-01",
        "fim": "2026-09-30",
        "rotulo": "uber",
        "total_cents": 1000,
        "total_formatado": "R$ 10,00",
        "quantidade": 1,
    }


async def test_consultar_gastos_accepts_a_natural_language_period() -> None:
    registry = build_registry(
        bank=[
            expense(date(2026, 9, 10), "UBER", 1000),
            expense(date(2026, 10, 10), "UBER", 2000),
        ]
    )

    result = await registry.invoke(
        "consultar_gastos", {"termos": ["uber"], "periodo": "mês passado"}
    )

    assert result["inicio"] == "2026-09-01"
    assert result["fim"] == "2026-09-30"
    assert result["total_cents"] == 1000


async def test_consultar_gastos_defaults_to_the_current_month() -> None:
    registry = build_registry(
        bank=[
            expense(date(2026, 9, 30), "UBER", 1000),
            expense(date(2026, 10, 2), "UBER", 2000),
        ]
    )

    result = await registry.invoke("consultar_gastos", {"termos": ["uber"]})

    assert result["inicio"] == "2026-10-01"
    assert result["fim"] == "2026-10-20"
    assert result["total_cents"] == 2000


async def test_consultar_gastos_without_a_subject_is_rejected() -> None:
    registry = build_registry()

    with pytest.raises(ToolInvocationError, match="resumo_periodo"):
        await registry.invoke("consultar_gastos", {"periodo": "este mês"})


async def test_consultar_gastos_rejects_an_unknown_category() -> None:
    registry = build_registry()

    with pytest.raises(ToolInvocationError) as error:
        await registry.invoke("consultar_gastos", {"categoria": "viagens"})

    assert "alimentacao" in str(error.value)


async def test_a_single_term_may_be_sent_as_a_string() -> None:
    registry = build_registry(bank=[expense(date(2026, 10, 3), "UBER", 2500)])

    result = await registry.invoke("consultar_gastos", {"termos": "uber"})

    assert result["total_cents"] == 2500


# --- periods ----------------------------------------------------------------


async def test_an_unrecognised_period_asks_for_iso_dates() -> None:
    registry = build_registry()

    with pytest.raises(ToolInvocationError, match="AAAA-MM-DD"):
        await registry.invoke(
            "consultar_gastos", {"termos": ["uber"], "periodo": "na época boa"}
        )


async def test_a_malformed_iso_date_is_reported() -> None:
    registry = build_registry()

    with pytest.raises(ToolInvocationError, match="inicio inválido"):
        await registry.invoke(
            "consultar_gastos",
            {"termos": ["uber"], "inicio": "20/09/2026", "fim": "2026-09-30"},
        )


async def test_an_inverted_window_is_rejected() -> None:
    registry = build_registry()

    with pytest.raises(ToolInvocationError, match="depois de fim"):
        await registry.invoke(
            "consultar_gastos",
            {"termos": ["uber"], "inicio": "2026-10-10", "fim": "2026-10-01"},
        )


async def test_a_half_open_window_is_rejected() -> None:
    registry = build_registry()

    with pytest.raises(ToolInvocationError, match="inicio e fim juntos"):
        await registry.invoke(
            "consultar_gastos", {"termos": ["uber"], "inicio": "2026-10-10"}
        )


# --- resumo_periodo ---------------------------------------------------------


async def test_resumo_periodo_reports_forecast_against_expense() -> None:
    registry = build_registry(
        entries=[
            entry(
                date(2026, 10, 1),
                "mercado previsto",
                30000,
                kind=EntryKind.FORECAST,
                category=Category.ALIMENTACAO,
            )
        ],
        bank=[expense(date(2026, 10, 5), "PADARIA", 12000)],
    )

    result = await registry.invoke("resumo_periodo", {"periodo": "este mês"})

    assert result["previsto_cents"] == 30000
    assert result["gasto_cents"] == 12000
    assert result["gasto_formatado"] == "R$ 120,00"
    food = next(
        item for item in result["categorias"] if item["categoria"] == "alimentacao"
    )
    assert food["situacao"] == "ok"
    assert food["rotulo"] == "Alimentação"


# --- listar_lancamentos -----------------------------------------------------


async def test_listar_lancamentos_marks_the_origin_of_each_item() -> None:
    registry = build_registry(
        entries=[entry(date(2026, 10, 4), "cinema", 5000)],
        bank=[expense(date(2026, 10, 5), "PADARIA", 900)],
    )

    result = await registry.invoke(
        "listar_lancamentos", {"periodo": "este mês"}
    )

    assert result["truncado"] is False
    assert result["total_itens"] == 2
    assert result["total_cents"] == 5900
    assert result["total_formatado"] == "R$ 59,00"
    assert {item["origem"] for item in result["itens"]} == {"manual", "banco"}


async def test_listar_lancamentos_truncates_and_sums_the_remainder() -> None:
    count = ITEM_LIMIT + 7
    registry = build_registry(
        bank=[
            expense(date(2026, 10, 1), f"COMPRA {index:03d}", 100)
            for index in range(count)
        ]
    )

    result = await registry.invoke(
        "listar_lancamentos", {"periodo": "este mês"}
    )

    assert result["truncado"] is True
    assert len(result["itens"]) == ITEM_LIMIT
    assert result["total_itens"] == count
    assert result["itens_omitidos"] == 7
    assert result["soma_omitida_cents"] == 700
    assert result["soma_omitida_formatada"] == "R$ 7,00"
    # The visible items plus the omitted sum must still reconstruct the total.
    visible = sum(item["valor_cents"] for item in result["itens"])
    assert visible + result["soma_omitida_cents"] == result["total_cents"]


# --- plano_de_gastos --------------------------------------------------------


async def test_plano_de_gastos_defaults_to_the_last_complete_month() -> None:
    registry = build_registry(
        bank=[
            expense(date(2026, 9, 10), "CINEMA", 10000, Category.LAZER),
            expense(date(2026, 10, 10), "CINEMA", 90000, Category.LAZER),
        ]
    )

    result = await registry.invoke("plano_de_gastos", {})

    assert result["inicio"] == "2026-09-01"
    assert result["fim"] == "2026-09-30"
    assert result["total_cents"] == 10000
    assert result["meta_economia_cents"] == 1000
    assert result["meta_economia_formatada"] == "R$ 10,00"


async def test_plano_de_gastos_honours_an_explicit_window() -> None:
    registry = build_registry(
        bank=[expense(date(2026, 10, 10), "CINEMA", 20000, Category.LAZER)]
    )

    result = await registry.invoke(
        "plano_de_gastos", {"inicio": "2026-10-01", "fim": "2026-10-31"}
    )

    assert result["inicio"] == "2026-10-01"
    assert result["total_cents"] == 20000
    assert result["categorias"][0]["categoria"] == "lazer"
    assert result["categorias"][0]["participacao_percent"] == 100


# --- ranking_meses ----------------------------------------------------------


async def test_ranking_meses_orders_months_by_spending() -> None:
    registry = build_registry(
        bank=[
            expense(date(2026, 8, 5), "A", 1000),
            expense(date(2026, 9, 5), "B", 5000),
            expense(date(2026, 10, 5), "C", 2000),
        ]
    )

    result = await registry.invoke("ranking_meses", {"meses": 6})

    assert [(item["ano"], item["mes"]) for item in result["ranking"]] == [
        (2026, 9),
        (2026, 10),
        (2026, 8),
    ]
    assert result["ranking"][0]["total_formatado"] == "R$ 50,00"


async def test_ranking_meses_rejects_a_window_out_of_range() -> None:
    registry = build_registry()

    with pytest.raises(ToolInvocationError, match="entre 1 e 60"):
        await registry.invoke("ranking_meses", {"meses": 0})


async def test_ranking_meses_rejects_a_non_integer_window() -> None:
    registry = build_registry()

    with pytest.raises(ToolInvocationError, match="inteiro"):
        await registry.invoke("ranking_meses", {"meses": "doze"})


# --- invariants -------------------------------------------------------------


async def test_every_amount_is_formatted_consistently_with_its_cents() -> None:
    registry = build_registry(
        entries=[entry(date(2026, 10, 4), "cinema", 123456)],
        bank=[expense(date(2026, 10, 5), "PADARIA", 98765)],
    )

    payloads = [
        await registry.invoke("consultar_gastos", {"termos": ["padaria"]}),
        await registry.invoke("resumo_periodo", {}),
        await registry.invoke("listar_lancamentos", {}),
        await registry.invoke("ranking_meses", {}),
        await registry.invoke(
            "plano_de_gastos", {"inicio": "2026-10-01", "fim": "2026-10-31"}
        ),
    ]

    for payload in payloads:
        _assert_amounts_match(payload)


def _assert_amounts_match(node: object) -> None:
    """Every ``*_formatado`` must be ``format_brl`` of its ``*_cents`` sibling."""
    if isinstance(node, dict):
        for key, value in node.items():
            if key.endswith(("_formatado", "_formatada")):
                cents_key = key.rsplit("_", 1)[0] + "_cents"
                assert cents_key in node, f"{key} has no {cents_key}"
                assert value == format_brl(node[cents_key]), key
            _assert_amounts_match(value)
    elif isinstance(node, list):
        for item in node:
            _assert_amounts_match(item)


async def test_the_bank_is_queried_for_the_window_the_tool_resolved() -> None:
    provider = FakeBankExpenses()
    registry = build_registry(bank_expenses=provider)

    await registry.invoke(
        "consultar_gastos",
        {"termos": ["uber"], "inicio": "2026-03-01", "fim": "2026-03-31"},
    )

    assert provider.calls == [(date(2026, 3, 1), date(2026, 3, 31))]
