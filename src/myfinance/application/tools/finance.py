"""The finance tools an LLM may call, built over the existing use cases.

No financial logic lives here: every handler is a thin adapter that turns a
JSON object into use-case arguments and the result back into JSON. Amounts are
always returned twice — as integer cents and as a pt-BR string — so the model
can quote a value without ever doing arithmetic of its own.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import date
from typing import Any

from myfinance.application.dto import SpendingQuery
from myfinance.application.errors import ToolInvocationError
from myfinance.application.periods import resolve_period
from myfinance.application.ports import Clock
from myfinance.application.tools.registry import ToolDefinition, ToolRegistry
from myfinance.application.use_cases.banking import HandleBankingQueryUseCase
from myfinance.application.use_cases.entries import (
    GetPeriodDetailsUseCase,
    GetPeriodSummaryUseCase,
)
from myfinance.application.use_cases.insights import GetTopSpendingMonthUseCase
from myfinance.application.use_cases.plans import GetSpendingPlanUseCase
from myfinance.application.use_cases.spending import SearchSpendingUseCase
from myfinance.domain.banking import BankingIntent
from myfinance.domain.categories import Category
from myfinance.domain.money import format_brl
from myfinance.domain.summary import CategoryBalance

__all__ = ["ITEM_LIMIT", "build_finance_tools"]

# Periods can hold hundreds of items; past this many the payload would crowd
# out the conversation, so the rest is handed over as a single sum.
ITEM_LIMIT = 50

_PERIOD_PROPERTIES: dict[str, Any] = {
    "periodo": {
        "type": "string",
        "description": (
            "Período em linguagem natural: 'este mês', 'mês passado', "
            "'setembro', 'setembro de 2025', 'últimos 30 dias', 'este ano', "
            "'2024'. Use inicio/fim para qualquer outra janela."
        ),
    },
    "inicio": {
        "type": "string",
        "description": "Primeiro dia da janela, em AAAA-MM-DD (inclusivo).",
    },
    "fim": {
        "type": "string",
        "description": "Último dia da janela, em AAAA-MM-DD (inclusivo).",
    },
}

_CATEGORY_VALUES = [category.value for category in Category]


def _schema(properties: Mapping[str, Any], required: Sequence[str] = ()) -> dict:
    return {
        "type": "object",
        "properties": dict(properties),
        "required": list(required),
    }


def _parse_day(raw: Any, field: str) -> date:
    if not isinstance(raw, str):
        raise ToolInvocationError(f"{field} deve ser uma string AAAA-MM-DD.")
    try:
        return date.fromisoformat(raw.strip())
    except ValueError as exc:
        raise ToolInvocationError(
            f"{field} inválido: {raw!r}. Use o formato AAAA-MM-DD."
        ) from exc


def _window(arguments: Mapping[str, Any], *, today: date) -> tuple[date, date]:
    """Resolve the period, preferring explicit ISO dates over a phrase.

    Falls back to the current month so a question without any period still
    answers something well defined.
    """
    start_raw = arguments.get("inicio")
    end_raw = arguments.get("fim")
    if start_raw is not None or end_raw is not None:
        if start_raw is None or end_raw is None:
            raise ToolInvocationError(
                "Informe inicio e fim juntos, ou use periodo."
            )
        start = _parse_day(start_raw, "inicio")
        end = _parse_day(end_raw, "fim")
        if start > end:
            raise ToolInvocationError("inicio não pode ser depois de fim.")
        return start, end

    reference = arguments.get("periodo")
    if reference is not None:
        if not isinstance(reference, str):
            raise ToolInvocationError("periodo deve ser uma string.")
        period = resolve_period(reference, today=today)
        if period is None:
            raise ToolInvocationError(
                f"Não reconheci o período {reference!r}. "
                "Use inicio e fim em AAAA-MM-DD."
            )
        return period

    return today.replace(day=1), today


def _coerce_category(raw: Any) -> Category | None:
    if raw is None:
        return None
    if not isinstance(raw, str):
        raise ToolInvocationError("categoria deve ser uma string.")
    try:
        return Category(raw.strip().lower())
    except ValueError as exc:
        raise ToolInvocationError(
            f"Categoria desconhecida: {raw!r}. "
            f"Use uma de: {', '.join(_CATEGORY_VALUES)}."
        ) from exc


def _coerce_terms(raw: Any) -> tuple[str, ...]:
    if raw is None:
        return ()
    if isinstance(raw, str):
        raw = [raw]
    if not isinstance(raw, list) or not all(
        isinstance(term, str) for term in raw
    ):
        raise ToolInvocationError("termos deve ser uma lista de strings.")
    return tuple(term.strip() for term in raw if term.strip())


def _amount(cents: int) -> dict[str, Any]:
    return {"cents": cents, "formatado": format_brl(cents)}


def _balance(balance: CategoryBalance) -> dict[str, Any]:
    return {
        "categoria": balance.category.value,
        "rotulo": balance.category.label,
        "previsto_cents": balance.forecast_cents,
        "previsto_formatado": format_brl(balance.forecast_cents),
        "gasto_cents": balance.expense_cents,
        "gasto_formatado": format_brl(balance.expense_cents),
        "situacao": balance.status.value,
    }


def _truncate(
    items: Sequence[dict[str, Any]], amounts: Sequence[int]
) -> dict[str, Any]:
    """Return at most ``ITEM_LIMIT`` items, summing whatever was left out."""
    payload: dict[str, Any] = {
        "itens": list(items[:ITEM_LIMIT]),
        "total_itens": len(items),
        "truncado": len(items) > ITEM_LIMIT,
    }
    if len(items) > ITEM_LIMIT:
        omitted = sum(amounts[ITEM_LIMIT:])
        payload["itens_omitidos"] = len(items) - ITEM_LIMIT
        payload["soma_omitida_cents"] = omitted
        payload["soma_omitida_formatada"] = format_brl(omitted)
    return payload


def build_finance_tools(
    *,
    clock: Clock,
    spending_search: SearchSpendingUseCase,
    period_summary: GetPeriodSummaryUseCase,
    period_details: GetPeriodDetailsUseCase,
    spending_plan: GetSpendingPlanUseCase,
    top_month: GetTopSpendingMonthUseCase,
    banking: HandleBankingQueryUseCase | None = None,
) -> ToolRegistry:
    """Wire the finance use cases into a registry of callable tools."""

    async def consultar_gastos(arguments: Mapping[str, Any]) -> dict[str, Any]:
        category = _coerce_category(arguments.get("categoria"))
        terms = _coerce_terms(arguments.get("termos"))
        if category is None and not terms:
            raise ToolInvocationError(
                "Informe categoria, termos, ou ambos — sem filtro a consulta "
                "não tem assunto. Para o gasto total do período use "
                "resumo_periodo."
            )
        start, end = _window(arguments, today=clock.today())
        query = SpendingQuery(
            period_reference=None, category=category, keywords=terms
        )
        total_cents, count = await spending_search.summarize(query, start, end)
        return {
            "inicio": start.isoformat(),
            "fim": end.isoformat(),
            "rotulo": category.label if category else ", ".join(terms),
            "total_cents": total_cents,
            "total_formatado": format_brl(total_cents),
            "quantidade": count,
        }

    async def resumo_periodo(arguments: Mapping[str, Any]) -> dict[str, Any]:
        start, end = _window(arguments, today=clock.today())
        summary = await period_summary.execute_window(start, end)
        return {
            "inicio": start.isoformat(),
            "fim": end.isoformat(),
            "previsto_cents": summary.total_forecast_cents,
            "previsto_formatado": format_brl(summary.total_forecast_cents),
            "gasto_cents": summary.total_expense_cents,
            "gasto_formatado": format_brl(summary.total_expense_cents),
            "categorias": [_balance(item) for item in summary.balances],
        }

    async def listar_lancamentos(
        arguments: Mapping[str, Any],
    ) -> dict[str, Any]:
        start, end = _window(arguments, today=clock.today())
        details = await period_details.execute_window(start, end)
        items = [
            {
                "dia": item.day.isoformat(),
                "descricao": item.description,
                "categoria": item.category.value,
                "valor_cents": item.amount_cents,
                "valor_formatado": format_brl(item.amount_cents),
                "origem": "banco" if item.from_bank else "manual",
            }
            for item in details.items
        ]
        total = sum(item.amount_cents for item in details.items)
        payload = {
            "inicio": start.isoformat(),
            "fim": end.isoformat(),
            "total_cents": total,
            "total_formatado": format_brl(total),
        }
        payload.update(
            _truncate(items, [item.amount_cents for item in details.items])
        )
        return payload

    async def plano_de_gastos(arguments: Mapping[str, Any]) -> dict[str, Any]:
        # With no period the use case's own default wins: a plan is built from
        # the last *complete* month, not from a partial current one.
        if any(arguments.get(key) is not None for key in _PERIOD_PROPERTIES):
            start, end = _window(arguments, today=clock.today())
            plan = await spending_plan.execute_window(start, end)
        else:
            plan = await spending_plan.execute()
        return {
            "inicio": plan.start.isoformat(),
            "fim": plan.end.isoformat(),
            "total_cents": plan.total_cents,
            "total_formatado": format_brl(plan.total_cents),
            "total_anterior_cents": plan.previous_total_cents,
            "total_anterior_formatado": format_brl(plan.previous_total_cents),
            "meta_economia_cents": plan.target_cents,
            "meta_economia_formatada": format_brl(plan.target_cents),
            "categorias": [
                {
                    "categoria": item.category.value,
                    "rotulo": item.category.label,
                    "total_cents": item.total_cents,
                    "total_formatado": format_brl(item.total_cents),
                    "participacao_percent": item.share_percent,
                    "variacao_percent": item.delta_percent,
                }
                for item in plan.categories
            ],
            "estabelecimentos": [
                {
                    "nome": merchant.name,
                    "total_cents": merchant.total_cents,
                    "total_formatado": format_brl(merchant.total_cents),
                    "quantidade": merchant.count,
                }
                for merchant in plan.merchants
            ],
            "cortes": [
                {
                    "rotulo": cut.label,
                    "atual_cents": cut.current_cents,
                    "atual_formatado": format_brl(cut.current_cents),
                    "corte_cents": cut.cut_cents,
                    "corte_formatado": format_brl(cut.cut_cents),
                }
                for cut in plan.cuts
            ],
        }

    async def ranking_meses(arguments: Mapping[str, Any]) -> dict[str, Any]:
        months = arguments.get("meses", 12)
        if not isinstance(months, int) or isinstance(months, bool):
            raise ToolInvocationError("meses deve ser um número inteiro.")
        if not 1 <= months <= 60:
            raise ToolInvocationError("meses deve estar entre 1 e 60.")
        message = await top_month.execute(months)
        return {
            "inicio": message.window_start.isoformat(),
            "fim": message.window_end.isoformat(),
            "ranking": [
                {
                    "ano": item.year,
                    "mes": item.month,
                    "total_cents": item.expense_cents,
                    "total_formatado": format_brl(item.expense_cents),
                }
                for item in message.ranking
            ],
            "categorias_do_mes_campeao": [
                _balance(item) for item in message.winner_balances
            ],
        }

    tools = [
        ToolDefinition(
            name="consultar_gastos",
            description=(
                "Soma quanto foi gasto com um assunto num período, juntando os "
                "lançamentos manuais e as despesas dos bancos conectados (sem "
                "duplicar). Filtre por categoria, por termos livres ('uber', "
                "'ifood', nome de loja) ou por ambos. Para comparar períodos, "
                "chame uma vez por período."
            ),
            parameters=_schema(
                {
                    "categoria": {
                        "type": "string",
                        "enum": _CATEGORY_VALUES,
                        "description": "Categoria a filtrar.",
                    },
                    "termos": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": (
                            "Palavras buscadas na descrição do gasto. "
                            "Qualquer termo que casar conta."
                        ),
                    },
                    **_PERIOD_PROPERTIES,
                }
            ),
            handler=consultar_gastos,
        ),
        ToolDefinition(
            name="resumo_periodo",
            description=(
                "Previsto contra realizado por categoria num período, com os "
                "totais. Use para 'quanto gastei no total', 'como estou no "
                "mês' ou para ver todas as categorias de uma vez."
            ),
            parameters=_schema(_PERIOD_PROPERTIES),
            handler=resumo_periodo,
        ),
        ToolDefinition(
            name="listar_lancamentos",
            description=(
                "Lista gasto por gasto num período, com dia, descrição, "
                "categoria e origem (manual ou banco). Use quando a pergunta "
                f"é 'quais', 'onde' ou 'me mostra'. Devolve no máximo "
                f"{ITEM_LIMIT} itens; se truncar, a soma do restante vem em "
                "soma_omitida_cents."
            ),
            parameters=_schema(_PERIOD_PROPERTIES),
            handler=listar_lancamentos,
        ),
        ToolDefinition(
            name="plano_de_gastos",
            description=(
                "Analisa um período e devolve a base de um plano de economia: "
                "participação de cada categoria, variação contra o período "
                "anterior, principais estabelecimentos, meta de 10% e cortes "
                "sugeridos. Os números já vêm calculados; escreva o plano em "
                "cima deles."
            ),
            parameters=_schema(_PERIOD_PROPERTIES),
            handler=plano_de_gastos,
        ),
        ToolDefinition(
            name="ranking_meses",
            description=(
                "Ranqueia os últimos meses por gasto total e detalha as "
                "categorias do mês mais caro. Use para 'qual mês gastei "
                "mais'."
            ),
            parameters=_schema(
                {
                    "meses": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": 60,
                        "description": "Quantos meses olhar para trás (padrão 12).",
                    }
                }
            ),
            handler=ranking_meses,
        ),
    ]

    if banking is not None:
        tools.extend(_banking_tools(banking))
    return ToolRegistry(tools)


def _banking_tools(
    banking: HandleBankingQueryUseCase,
) -> list[ToolDefinition]:
    """Build the three bank tools over the intent-routed banking use case.

    The intent is passed explicitly so no routing happens; ``text`` only feeds
    the date window of the transactions query.
    """

    async def contas_bancarias(_arguments: Mapping[str, Any]) -> dict[str, Any]:
        answer = await banking.execute("", intent=BankingIntent.ACCOUNTS)
        accounts = getattr(answer, "accounts", None)
        if accounts is None:
            return {"conectado": False, "contas": []}
        return {
            "conectado": True,
            "contas": [
                {
                    "nome": account.name,
                    "tipo": account.type,
                    "instituicao": account.institution,
                    "saldo_cents": account.balance_cents,
                    "saldo_formatado": format_brl(account.balance_cents),
                }
                for account in accounts
            ],
        }

    async def transacoes_bancarias(
        arguments: Mapping[str, Any],
    ) -> dict[str, Any]:
        reference = arguments.get("periodo")
        if reference is not None and not isinstance(reference, str):
            raise ToolInvocationError("periodo deve ser uma string.")
        answer = await banking.execute(
            reference or "", intent=BankingIntent.TRANSACTIONS
        )
        transactions = getattr(answer, "transactions", None)
        if transactions is None:
            return {"conectado": False, "itens": [], "total_itens": 0}
        items = [
            {
                "dia": transaction.day.isoformat(),
                "descricao": transaction.description,
                "valor_cents": transaction.amount_cents,
                "valor_formatado": format_brl(transaction.amount_cents),
                "sentido": transaction.direction,
                "categoria_banco": transaction.category,
            }
            for transaction in transactions
        ]
        payload: dict[str, Any] = {
            "conectado": True,
            "inicio": answer.start.isoformat(),
            "fim": answer.end.isoformat(),
        }
        payload.update(
            _truncate(items, [item.amount_cents for item in transactions])
        )
        return payload

    async def titular_conta(_arguments: Mapping[str, Any]) -> dict[str, Any]:
        answer = await banking.execute("", intent=BankingIntent.IDENTITY)
        identity = getattr(answer, "identity", None)
        if identity is None:
            return {"conectado": False, "titular": None}
        return {"conectado": True, "titular": identity.full_name}

    return [
        ToolDefinition(
            name="contas_bancarias",
            description=(
                "Lista as contas bancárias conectadas e seus saldos atuais."
            ),
            parameters=_schema({}),
            handler=contas_bancarias,
        ),
        ToolDefinition(
            name="transacoes_bancarias",
            description=(
                "Extrato bruto do banco, incluindo entradas e transferências "
                "que consultar_gastos exclui de propósito. Para somar gastos "
                "prefira consultar_gastos; use este só quando a pergunta é "
                "sobre o extrato em si."
            ),
            parameters=_schema(
                {
                    "periodo": {
                        "type": "string",
                        "description": (
                            "Dia ou mês do extrato, em linguagem natural "
                            "('hoje', 'ontem', 'este mês'). Padrão: hoje."
                        ),
                    }
                }
            ),
            handler=transacoes_bancarias,
        ),
        ToolDefinition(
            name="titular_conta",
            description="Nome do titular da conta, quando o banco informa.",
            parameters=_schema({}),
            handler=titular_conta,
        ),
    ]
