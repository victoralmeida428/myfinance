"""The tool-calling loop that answers free-form finance questions.

The model owns the plan: it decides which tools to call, how many times and
with which arguments, then writes the reply. Every number it quotes comes from
a tool payload, which carries both the integer cents and the pt-BR rendering,
so the model never has to compute or format anything.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Callable, Sequence
from datetime import date

from myfinance.application.dto import AgentAnswer
from myfinance.application.errors import ApplicationError, ProviderError
from myfinance.application.ports import Clock, ToolCallingLanguageModel
from myfinance.application.tools.registry import ToolRegistry
from myfinance.application.use_cases.common import run_with_timeout
from myfinance.domain.categories import Category
from myfinance.domain.models import ChatMessage, ToolCall

__all__ = ["AnswerQuestionUseCase"]

_LOGGER = logging.getLogger(__name__)

_MAX_STEPS = 6
_TIMEOUT_SECONDS = 90.0
_TIMEOUT_MESSAGE = "A consulta demorou demais. Tente novamente."

_SYSTEM_PROMPT = """\
Você é o assistente financeiro pessoal de quem está conversando. Responda em \
português do Brasil.

Hoje é {today}. As categorias existentes são: {categories}.

Regras que você nunca quebra:
1. Nunca calcule, some, subtraia, divida ou estime um valor. Todo número vem \
de uma ferramenta.
2. Ao citar um valor, copie o campo já formatado da ferramenta (os que terminam \
em _formatado). Nunca converta centavos você mesmo.
3. Chame quantas ferramentas precisar antes de responder. Para comparar dois \
períodos, chame a ferramenta uma vez para cada período.
4. Se os dados não respondem a pergunta, diga isso. Nunca preencha a lacuna \
com suposição.
5. Responda curto e direto, em tom de conversa de WhatsApp. Texto puro, sem \
markdown, sem tabelas, sem títulos.
6. Nunca mencione ferramentas, parâmetros, JSON, tokens, URLs ou qualquer \
detalhe técnico. Fale como uma pessoa que já sabe a resposta.\
"""


class AnswerQuestionUseCase:
    """Answer a question by letting the model drive the finance tools.

    Returns ``None`` whenever the agent cannot produce an answer — the provider
    failed to cooperate, the step budget ran out, or the reply came back empty.
    Callers treat that as "use the deterministic path instead", so a bad day at
    the provider degrades the bot to its previous behaviour rather than
    breaking it.
    """

    def __init__(
        self,
        model: ToolCallingLanguageModel,
        registry_factory: Callable[[], ToolRegistry],
        clock: Clock,
        *,
        max_steps: int = _MAX_STEPS,
        timeout_seconds: float = _TIMEOUT_SECONDS,
    ) -> None:
        self._model = model
        self._registry_factory = registry_factory
        self._clock = clock
        self._max_steps = max_steps
        self._timeout_seconds = timeout_seconds

    async def execute(
        self, text: str, history: Sequence[ChatMessage] = ()
    ) -> AgentAnswer | None:
        try:
            return await run_with_timeout(
                self._run(text, history),
                self._timeout_seconds,
                _TIMEOUT_MESSAGE,
            )
        except ProviderError as exc:
            _LOGGER.warning("Agent gave up with %s", type(exc).__name__)
            return None

    async def _run(
        self, text: str, history: Sequence[ChatMessage]
    ) -> AgentAnswer | None:
        # A fresh registry per turn: it closes over a bank cache that must not
        # outlive the question that filled it.
        registry = self._registry_factory()
        tools = registry.definitions()
        messages: list[ChatMessage] = [
            ChatMessage(role="system", content=self._system_prompt()),
            *history,
            ChatMessage(role="user", content=text),
        ]

        for _ in range(self._max_steps):
            turn = await self._model.complete_with_tools(messages, tools)
            if not turn.tool_calls:
                answer = (turn.text or "").strip()
                return AgentAnswer(text=answer) if answer else None

            messages.append(
                ChatMessage(
                    role="assistant",
                    content=turn.text or "",
                    tool_calls=turn.tool_calls,
                )
            )
            # DeepSeek requires exactly one tool reply per call, in the order
            # the calls were made, before any other message.
            results = await asyncio.gather(
                *(self._invoke(registry, call) for call in turn.tool_calls)
            )
            messages.extend(
                ChatMessage(role="tool", content=result, tool_call_id=call.id)
                for call, result in zip(turn.tool_calls, results, strict=True)
            )

        _LOGGER.warning("Agent hit the %s step budget", self._max_steps)
        return None

    async def _invoke(self, registry: ToolRegistry, call: ToolCall) -> str:
        """Run one tool, rendering a bad request as content the model can read.

        ``ProviderError`` is deliberately not caught: when the bank is down the
        whole answer would be wrong, so the turn is abandoned and the caller
        explains the failure.
        """
        try:
            payload = await registry.invoke(call.name, call.arguments)
        except ApplicationError as exc:
            _LOGGER.info("Tool %s rejected its arguments: %s", call.name, exc)
            return json.dumps({"erro": str(exc)}, ensure_ascii=False)
        return json.dumps(payload, ensure_ascii=False, default=str)

    def _system_prompt(self) -> str:
        return _SYSTEM_PROMPT.format(
            today=_render_today(self._clock.today()),
            categories=", ".join(
                f"{category.value} ({category.label})" for category in Category
            ),
        )


def _render_today(today: date) -> str:
    return f"{today:%d/%m/%Y}"
