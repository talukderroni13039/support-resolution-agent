"""Input validation (spec section 6.1). Runs before anything is stored or sent to the model.

| Check              | Rule                                              | Result                 |
|--------------------|---------------------------------------------------|------------------------|
| Control characters | Stripped (newlines and tabs are kept)             | message continues      |
| Message present    | 1 to 2,000 characters after trimming              | 422 VALIDATION_ERROR   |
| Card-like numbers  | 13 to 19 digit sequences masked                   | message continues      |
| Session            | Exists, and belongs to the customer when one is given | 404 / 403          |
| Rate cap           | At most SESSION_MAX_MESSAGES_PER_HOUR per chat    | 429 RATE_LIMITED       |

Order numbers are normalised where they are used: by the tool schemas and by query analysis.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from src.core.clock import Clock
from src.core.config import Settings
from src.core.exceptions import ApiError, validation_error
from src.domains.chat.guardrails.redaction import mask_card_numbers
from src.domains.chat.models import Conversation, Message

MAX_MESSAGE_CHARS = 2000
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f\u200b-\u200f\u202a-\u202e\u2060-\u2064\ufeff]")
_ORDER_NUMBER = re.compile(r"^\s*(?:order\s*)?(?:number\s*)?#?\s*(\d{4,6})\s*$", re.IGNORECASE)


@dataclass(frozen=True)
class CleanMessage:
    text: str
    cards_masked: int
    control_chars_removed: int

    def to_dict(self) -> dict:
        return {"cards_masked": self.cards_masked, "control_chars_removed": self.control_chars_removed}


def clean_message(raw: str) -> CleanMessage:
    without_control, removed = _CONTROL.subn("", raw or "")
    text = without_control.strip()
    if not 1 <= len(text) <= MAX_MESSAGE_CHARS:
        raise validation_error(f"Message must be 1 to {MAX_MESSAGE_CHARS} characters.")
    masked, cards = mask_card_numbers(text)
    return CleanMessage(text=masked, cards_masked=cards, control_chars_removed=removed)


def normalize_order_number(value: str | None) -> str | None:
    """`#1042`, `order 1042` -> `1042`. Anything that is not 4 to 6 digits counts as not provided."""
    if not value:
        return None
    match = _ORDER_NUMBER.match(str(value))
    return match.group(1) if match else None


def check_session_owner(conversation: Conversation, customer_id: str | None) -> None:
    if customer_id and conversation.customer_id != customer_id:
        raise ApiError("SESSION_FORBIDDEN", "This chat session belongs to another customer.", 403)


def check_rate(db: Session, conversation_id: str, clock: Clock, settings: Settings) -> None:
    since = clock.now() - timedelta(hours=1)
    sent = db.scalar(
        select(func.count())
        .select_from(Message)
        .where(
            Message.conversation_id == conversation_id,
            Message.role == "customer",
            Message.created_at > since,
        )
    )
    if (sent or 0) >= settings.session_max_messages_per_hour:
        raise ApiError(
            "RATE_LIMITED",
            f"This chat has reached {settings.session_max_messages_per_hour} messages in the last hour. "
            "Please try again later.",
            429,
        )
