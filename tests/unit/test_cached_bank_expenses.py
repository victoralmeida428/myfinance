"""Unit tests for the per-turn bank expense cache."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date
from uuid import uuid4

import pytest

from myfinance.application.errors import ProviderError
from myfinance.domain.banking import BankExpense
from myfinance.domain.categories import Category
from myfinance.infrastructure.cached_bank_expenses import (
    CachedBankExpenseProvider,
)

START = date(2026, 10, 1)
END = date(2026, 10, 20)


class CountingProvider:
    def __init__(self) -> None:
        self.calls: list[tuple[date, date]] = []

    async def expenses(self, start: date, end: date) -> Sequence[BankExpense]:
        self.calls.append((start, end))
        return (
            BankExpense(
                id=uuid4(),
                day=start,
                description="PADARIA",
                amount_cents=900,
                category=Category.ALIMENTACAO,
                institution="Banco",
            ),
        )


class RaisingProvider:
    def __init__(self) -> None:
        self.calls = 0

    async def expenses(self, start: date, end: date) -> Sequence[BankExpense]:
        self.calls += 1
        raise ProviderError("o banco não respondeu")


async def test_the_same_window_is_fetched_once() -> None:
    inner = CountingProvider()
    cached = CachedBankExpenseProvider(inner)

    first = await cached.expenses(START, END)
    second = await cached.expenses(START, END)

    assert inner.calls == [(START, END)]
    assert first is second


async def test_a_different_window_is_fetched_again() -> None:
    inner = CountingProvider()
    cached = CachedBankExpenseProvider(inner)

    await cached.expenses(START, END)
    await cached.expenses(date(2026, 9, 1), date(2026, 9, 30))

    assert inner.calls == [
        (START, END),
        (date(2026, 9, 1), date(2026, 9, 30)),
    ]


async def test_a_new_instance_starts_cold() -> None:
    inner = CountingProvider()

    await CachedBankExpenseProvider(inner).expenses(START, END)
    await CachedBankExpenseProvider(inner).expenses(START, END)

    assert len(inner.calls) == 2


async def test_a_failure_is_not_cached() -> None:
    inner = RaisingProvider()
    cached = CachedBankExpenseProvider(inner)

    for _ in range(2):
        with pytest.raises(ProviderError):
            await cached.expenses(START, END)

    assert inner.calls == 2
