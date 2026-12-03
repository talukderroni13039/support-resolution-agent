"""Request bodies for the chat endpoints."""

from __future__ import annotations

from pydantic import BaseModel, Field, field_validator

MAX_MESSAGE_CHARS = 2000


class CreateSessionRequest(BaseModel):
    customer_id: str = Field(min_length=1)


class ChatMessageRequest(BaseModel):
    session_id: str = Field(min_length=1)
    message: str
    include_trace: bool = False

    @field_validator("message")
    @classmethod
    def message_length(cls, value: str) -> str:
        value = value.strip()
        if not 1 <= len(value) <= MAX_MESSAGE_CHARS:
            raise ValueError(f"Message must be 1 to {MAX_MESSAGE_CHARS} characters.")
        return value
