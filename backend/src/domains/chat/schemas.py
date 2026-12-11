"""Request bodies for the chat endpoints."""

from __future__ import annotations

from pydantic import BaseModel, Field, field_validator

from src.core.exceptions import ApiError
from src.domains.chat.guardrails.input_guard import MAX_MESSAGE_CHARS, clean_message  # noqa: F401


class CreateSessionRequest(BaseModel):
    customer_id: str = Field(min_length=1)


class ChatMessageRequest(BaseModel):
    session_id: str = Field(min_length=1)
    message: str
    include_trace: bool = False
    # The customer the client is signed in as. When sent, the session must belong to them (403 if not).
    customer_id: str | None = None

    @field_validator("message")
    @classmethod
    def message_length(cls, value: str) -> str:
        # The same rule the input guard applies; checked here too so a bad body is a 422 at once.
        try:
            clean_message(value)
        except ApiError as exc:
            raise ValueError(exc.message) from exc
        return value  # the chat service cleans and masks it; nothing is stored from here
