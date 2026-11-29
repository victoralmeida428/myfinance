"""A request-scoped memo in front of the live bank expense provider."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date

from myfinance.application.ports import BankExpenseProvider
from myfinance.domain.banking import BankExpense

__all__ = ["CachedBankExpenseProvider"]


class CachedBankExpenseProvider:
    """Fetch each window from the bank at most once.

    ``PluggyBankExpenseProvider`` goes to the network on every call and never
    persists. An agent turn may query several overlapping windows, so without
    this decorator one question would mean several identical round-trips.
    Instances are meant to live for a single turn and be discarded with it;
    nothing here invalidates, because a turn is short enough not to need it.
    """

    __slots__ = ("_cache", "_inner")

    def __init__(self, inner: BankExpenseProvider) -> None:
        self._inner = inner
        self._cache: dict[tuple[date, date], Sequence[BankExpense]] = {}

    async def expenses(
        self, start: date, end: date
    ) -> Sequence[BankExpense]:
        key = (start, end)
        cached = self._cache.get(key)
        if cached is not None:
            return cached
        expenses = await self._inner.expenses(start, end)
        self._cache[key] = expenses
        return expenses
