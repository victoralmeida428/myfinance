"""Domain models: immutable value objects and entities."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, Literal

from myfinance.domain.exceptions import InvalidClientUserId

__all__ = ["ChatMessage", "ClientUserId", "ConnectToken", "ToolCall"]


@dataclass(frozen=True, slots=True)
class ClientUserId:
    """Identifier of a client user, as known by the payments provider."""

    value: str

    def __post_init__(self) -> None:
        value = self.value.strip()
        if not value:
            raise InvalidClientUserId("client_user_id must not be empty.")
        object.__setattr__(self, "value", value)


@dataclass(frozen=True, slots=True)
class ConnectToken:
    """Short-lived token used by the client to open the connect widget."""

    value: str = field(repr=False)

    def reveal(self) -> str:
        """Return the raw token; only presentation code should call this."""
        return self.value

    def __repr__(self) -> str:
        return "ConnectToken(***)"

    def __str__(self) -> str:
        return "***"


@dataclass(frozen=True, slots=True)
class ToolCall:
    """A tool the model asked to run, with its arguments already decoded."""

    id: str
    name: str
    arguments: dict[str, Any]


@dataclass(frozen=True, slots=True)
class ChatMessage:
    """A single message in a chat completion request."""

    role: Literal["system", "user", "assistant", "tool"]
    content: str
    tool_calls: tuple[ToolCall, ...] = ()
    tool_call_id: str | None = None

    def as_dict(self) -> dict[str, Any]:
        """Render the message in the provider's wire format.

        The tool fields are only emitted when set, so plain conversations keep
        producing exactly ``{"role": ..., "content": ...}``.
        """
        payload: dict[str, Any] = {"role": self.role, "content": self.content}
        if self.tool_calls:
            payload["tool_calls"] = [
                {
                    "id": call.id,
                    "type": "function",
                    "function": {
                        "name": call.name,
                        "arguments": json.dumps(
                            call.arguments, ensure_ascii=False
                        ),
                    },
                }
                for call in self.tool_calls
            ]
        if self.tool_call_id is not None:
            payload["tool_call_id"] = self.tool_call_id
        return payload
