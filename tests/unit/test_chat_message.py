"""The chat message wire format, including the tool fields added for the agent."""

from __future__ import annotations

from myfinance.domain.models import ChatMessage, ToolCall


def test_a_plain_message_renders_only_role_and_content() -> None:
    message = ChatMessage(role="user", content="quanto gastei?")

    # The five non-agent adapters depend on this payload staying exactly this
    # shape, so no empty tool fields may leak into it.
    assert message.as_dict() == {"role": "user", "content": "quanto gastei?"}


def test_every_plain_role_renders_the_same_way() -> None:
    for role in ("system", "user", "assistant"):
        assert ChatMessage(role=role, content="x").as_dict() == {
            "role": role,
            "content": "x",
        }


def test_tool_calls_render_in_the_openai_function_shape() -> None:
    message = ChatMessage(
        role="assistant",
        content="",
        tool_calls=(
            ToolCall(
                id="call_1",
                name="consultar_gastos",
                arguments={"periodo": "este mês"},
            ),
        ),
    )

    assert message.as_dict() == {
        "role": "assistant",
        "content": "",
        "tool_calls": [
            {
                "id": "call_1",
                "type": "function",
                "function": {
                    "name": "consultar_gastos",
                    "arguments": '{"periodo": "este mês"}',
                },
            }
        ],
    }


def test_tool_arguments_keep_their_accents_unescaped() -> None:
    message = ChatMessage(
        role="assistant",
        content="",
        tool_calls=(
            ToolCall(id="c", name="t", arguments={"periodo": "mês passado"}),
        ),
    )

    arguments = message.as_dict()["tool_calls"][0]["function"]["arguments"]
    assert arguments == '{"periodo": "mês passado"}'


def test_a_tool_reply_carries_the_call_id() -> None:
    message = ChatMessage(
        role="tool", content='{"total_cents": 1000}', tool_call_id="call_1"
    )

    assert message.as_dict() == {
        "role": "tool",
        "content": '{"total_cents": 1000}',
        "tool_call_id": "call_1",
    }


def test_messages_stay_immutable_and_comparable() -> None:
    call = ToolCall(id="c", name="t", arguments={})
    first = ChatMessage(role="assistant", content="", tool_calls=(call,))
    second = ChatMessage(role="assistant", content="", tool_calls=(call,))

    assert first == second
