"""Composition root for the Telegram bot.

Only this module knows which infrastructure adapters implement the application
ports. Handlers receive the conversation and the command use cases ready to use.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from dataclasses import dataclass

from myfinance.accounts import AccountProfile
from myfinance.application.ports import (
    ConversationMemory,
    FollowUpResolver,
    LanguageModel,
    ProcessedUpdateRepository,
    SpendingQueryParser,
)
from myfinance.application.tools.finance import build_finance_tools
from myfinance.application.tools.registry import ToolRegistry
from myfinance.application.use_cases import (
    AnswerQuestionUseCase,
    CompareSpendingUseCase,
    ExplainFailureUseCase,
    GetDailySummaryUseCase,
    GetDayDetailsUseCase,
    GetPeriodDetailsUseCase,
    GetPeriodSummaryUseCase,
    GetSpendingPlanUseCase,
    GetSummaryUseCase,
    GetTopSpendingMonthUseCase,
    HandleBankingQueryUseCase,
    HandleConversationMessageUseCase,
    HandleMessageUseCase,
    RegisterEntryUseCase,
    RegisterPluggyItemUseCase,
    SearchSpendingUseCase,
)
from myfinance.config import Settings
from myfinance.infrastructure.categorization import (
    FallbackCategoryClassifier,
    JevCategoryClassifier,
    KeywordCategoryClassifier,
)
from myfinance.infrastructure.cached_bank_expenses import (
    CachedBankExpenseProvider,
)
from myfinance.infrastructure.clock import SystemClock
from myfinance.infrastructure.deepseek import DeepSeekLanguageModel
from myfinance.infrastructure.parsing.comparison import (
    LlmSpendingComparisonNarrator,
)
from myfinance.infrastructure.parsing.composite import CompositeMessageParser
from myfinance.infrastructure.parsing.dates import PortugueseDateResolver
from myfinance.infrastructure.parsing.deterministic import (
    DeterministicMessageParser,
)
from myfinance.infrastructure.parsing.follow_up import LlmFollowUpResolver
from myfinance.infrastructure.parsing.gate import JevLLMGate
from myfinance.infrastructure.parsing.llm import LlmMessageParser
from myfinance.infrastructure.parsing.references import (
    PortugueseDateReferenceExtractor,
)
from myfinance.infrastructure.parsing.spending_plan import (
    LlmSpendingPlanNarrator,
)
from myfinance.infrastructure.parsing.spending_query import (
    DeterministicSpendingQueryParser,
    LlmSpendingQueryParser,
)
from myfinance.infrastructure.pluggy_bank_expenses import (
    PluggyBankExpenseProvider,
)
from myfinance.infrastructure.pluggy_banking import PluggyBankingProvider
from myfinance.infrastructure.routing import (
    CompositeIntentRouter,
    CompositeMessageIntentRouter,
    JevIntentRouter,
    JevMessageIntentRouter,
    KeywordIntentRouter,
)
from myfinance.infrastructure.sqlite import (
    SqliteBankingRepository,
    SqliteConversationMemory,
    SqliteDatabase,
    SqliteEntryRepository,
    SqlitePluggyItemRepository,
    SqliteProcessedUpdateRepository,
)
from myfinance.presentation.telegram.conversation import TelegramConversation

__all__ = [
    "BotAccount",
    "BotContainer",
    "build_bot_accounts",
    "build_container",
    "build_finance_registry",
    "build_follow_up_resolver",
    "build_spending_parser",
]

_LOGGER = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class BotContainer:
    """Entry points the Telegram handlers need."""

    conversation: TelegramConversation
    summary: GetSummaryUseCase
    details: GetDayDetailsUseCase
    updates: ProcessedUpdateRepository
    register_item: RegisterPluggyItemUseCase


@dataclass(frozen=True, slots=True)
class BotAccount:
    """A configured account together with its fully wired bot container."""

    profile: AccountProfile
    container: BotContainer


def build_bot_accounts(
    profiles: Sequence[AccountProfile],
) -> tuple[BotAccount, ...]:
    """Build one isolated container per configured account."""
    return tuple(
        BotAccount(profile=profile, container=build_container(profile.settings))
        for profile in profiles
    )


def build_container(settings: Settings) -> BotContainer:
    """Wire the adapters and use cases used by the bot process."""
    clock = SystemClock(settings.timezone)
    resolver = PortugueseDateResolver()
    database = SqliteDatabase(settings.database_path)
    entries = SqliteEntryRepository(database)
    updates = SqliteProcessedUpdateRepository(database)

    category_classifier = _build_classifier(settings)
    model = _build_model(settings)
    explain_failure = ExplainFailureUseCase(model) if model is not None else None

    parser = CompositeMessageParser(
        DeterministicMessageParser(resolver, category_classifier),
        LlmMessageParser(model, category_classifier)
        if model is not None
        else None,
        JevLLMGate(settings) if _has_categorizer_token(settings) else None,
    )

    register = RegisterEntryUseCase(entries, clock)
    intent_classifier = (
        JevMessageIntentRouter(settings)
        if _has_categorizer_token(settings)
        else None
    )

    items = SqlitePluggyItemRepository(database)
    banking_repository = SqliteBankingRepository(database)
    provider = PluggyBankingProvider(settings)
    bank_expenses = PluggyBankExpenseProvider(
        provider, items, category_classifier
    )
    summary = GetDailySummaryUseCase(entries, clock, resolver, bank_expenses)
    period_summary = GetPeriodSummaryUseCase(entries, clock, bank_expenses)
    top_month = GetTopSpendingMonthUseCase(entries, bank_expenses, clock)

    keyword_intent = KeywordIntentRouter()
    jev_intent = JevIntentRouter(settings) if _has_categorizer_token(settings) else None
    banking_router = CompositeIntentRouter(keyword_intent, jev_intent)
    message_router = CompositeMessageIntentRouter(
        keyword_intent, jev_intent, classifier=intent_classifier
    )

    register_item = RegisterPluggyItemUseCase(items, clock)
    banking = HandleBankingQueryUseCase(
        banking_router,
        items,
        provider,
        banking_repository,
        clock,
        resolver,
        PortugueseDateReferenceExtractor(),
    )
    spending_parser = build_spending_parser(settings, model)
    spending_search = SearchSpendingUseCase(
        entries,
        bank_expenses,
        clock,
        PortugueseDateReferenceExtractor(),
        resolver,
        spending_parser,
    )
    spending_comparison = CompareSpendingUseCase(
        spending_search,
        clock,
        narrator=(
            LlmSpendingComparisonNarrator(model)
            if model is not None
            else None
        ),
    )
    spending_plan = GetSpendingPlanUseCase(
        entries,
        bank_expenses,
        clock,
        LlmSpendingPlanNarrator(model) if model is not None else None,
    )
    period_details = GetPeriodDetailsUseCase(
        entries,
        bank_expenses,
        clock,
        PortugueseDateReferenceExtractor(),
        resolver,
    )
    messages = HandleMessageUseCase(
        message_router,
        parser,
        register,
        clock,
        summary,
        PortugueseDateReferenceExtractor(),
        period_summary,
        top_month,
        spending_search,
        spending_plan,
        period_details,
        spending_comparison,
    )

    memory = SqliteConversationMemory(database)
    follow_up = build_follow_up_resolver(settings, model)

    agent = None
    if settings.agent_enabled and model is not None:
        agent = AnswerQuestionUseCase(
            model,
            # One registry per turn, each over its own bank cache, so a stale
            # window never leaks from one question into the next.
            lambda: _finance_registry(
                entries=entries,
                bank_expenses=CachedBankExpenseProvider(bank_expenses),
                clock=clock,
                banking=banking,
                resolver=resolver,
                spending_parser=spending_parser,
            ),
            clock,
            max_steps=settings.agent_max_steps,
            timeout_seconds=settings.agent_timeout_seconds,
        )
    elif settings.agent_enabled:
        _LOGGER.warning(
            "AGENT_ENABLED is set but no DeepSeek key is configured; "
            "falling back to the deterministic path."
        )

    return BotContainer(
        conversation=TelegramConversation(
            incoming=HandleConversationMessageUseCase(
                message_router, banking, messages, agent
            ),
            memory=memory,
            follow_up=follow_up,
            explain_failure=explain_failure,
            rewrite_follow_ups=agent is None,
        ),
        summary=GetSummaryUseCase(period_summary, summary),
        details=GetDayDetailsUseCase(entries, clock, resolver),
        updates=updates,
        register_item=register_item,
    )


def build_finance_registry(settings: Settings) -> ToolRegistry:
    """Build the finance tool surface on its own, without the Telegram bot.

    The MCP server uses this: the model lives in the MCP client, so no LLM key
    is needed here and none is read.
    """
    clock = SystemClock(settings.timezone)
    resolver = PortugueseDateResolver()
    database = SqliteDatabase(settings.database_path)
    entries = SqliteEntryRepository(database)
    items = SqlitePluggyItemRepository(database)
    provider = PluggyBankingProvider(settings)
    bank_expenses = PluggyBankExpenseProvider(
        provider, items, _build_classifier(settings)
    )
    banking = HandleBankingQueryUseCase(
        CompositeIntentRouter(KeywordIntentRouter(), None),
        items,
        provider,
        SqliteBankingRepository(database),
        clock,
        resolver,
        PortugueseDateReferenceExtractor(),
    )
    return _finance_registry(
        entries=entries,
        bank_expenses=bank_expenses,
        clock=clock,
        banking=banking,
        resolver=resolver,
        spending_parser=DeterministicSpendingQueryParser(),
    )


def _finance_registry(
    *,
    entries: SqliteEntryRepository,
    bank_expenses: PluggyBankExpenseProvider | CachedBankExpenseProvider,
    clock: SystemClock,
    banking: HandleBankingQueryUseCase,
    resolver: PortugueseDateResolver,
    spending_parser: SpendingQueryParser,
) -> ToolRegistry:
    """Rebuild the query use cases over one bank provider and expose them.

    The use cases are cheap value-like objects, so building them per turn costs
    nothing and keeps each registry bound to its own bank provider.
    """
    references = PortugueseDateReferenceExtractor()
    return build_finance_tools(
        clock=clock,
        spending_search=SearchSpendingUseCase(
            entries, bank_expenses, clock, references, resolver, spending_parser
        ),
        period_summary=GetPeriodSummaryUseCase(entries, clock, bank_expenses),
        period_details=GetPeriodDetailsUseCase(
            entries, bank_expenses, clock, references, resolver
        ),
        # No narrator: the plan's prose is the agent's job, and a second
        # chained LLM call would only slow the turn down.
        spending_plan=GetSpendingPlanUseCase(entries, bank_expenses, clock),
        top_month=GetTopSpendingMonthUseCase(entries, bank_expenses, clock),
        banking=banking,
    )


def build_spending_parser(
    settings: Settings, model: LanguageModel | None
) -> SpendingQueryParser:
    """Choose the LLM parser when a model is configured, else the fallback."""
    if model is not None and _has_llm_key(settings):
        return LlmSpendingQueryParser(model)
    return DeterministicSpendingQueryParser()


def build_follow_up_resolver(
    settings: Settings, model: LanguageModel | None
) -> FollowUpResolver | None:
    """Build the follow-up resolver only when a language model is available."""
    if model is None or not _has_llm_key(settings):
        return None
    return LlmFollowUpResolver(model)


def _build_classifier(
    settings: Settings,
) -> KeywordCategoryClassifier | FallbackCategoryClassifier:
    keyword = KeywordCategoryClassifier()
    if _has_categorizer_token(settings):
        return FallbackCategoryClassifier(
            JevCategoryClassifier(settings), keyword
        )
    return keyword


def _build_model(settings: Settings) -> LanguageModel | None:
    if not _has_llm_key(settings):
        return None
    return DeepSeekLanguageModel(settings)


def _has_llm_key(settings: Settings) -> bool:
    """Return whether a DeepSeek API key is configured for the LLM fallback."""
    secret = settings.deepseek_api_key
    if secret is None:
        return False
    return bool(secret.get_secret_value().strip())


def _has_categorizer_token(settings: Settings) -> bool:
    """Return whether a TypeSafe token is configured for the Jev categorizer."""
    secret = settings.categorizer_api_token
    if secret is None:
        return False
    return bool(secret.get_secret_value().strip())
