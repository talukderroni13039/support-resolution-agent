"""Conversations and messages: create, append, reload, and the recent history sent to the agent."""

from __future__ import annotations

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from src.core.clock import Clock, iso_utc
from src.core.database import new_id
from src.domains.chat.models import Conversation, Message


def create_conversation(db: Session, customer_id: str, clock: Clock) -> Conversation:
    now = clock.now()
    conversation = Conversation(
        id=new_id("cnv"), customer_id=customer_id, status="open", created_at=now, updated_at=now
    )
    db.add(conversation)
    db.commit()
    return conversation


def get_conversation(db: Session, session_id: str) -> Conversation | None:
    return db.get(Conversation, session_id)


def add_message(
    db: Session,
    conversation: Conversation,
    role: str,
    content: str,
    clock: Clock,
    response_type: str | None = None,
    run_id: str | None = None,
) -> Message:
    seq = (
        db.scalar(select(func.count()).select_from(Message).where(Message.conversation_id == conversation.id))
        or 0
    )
    now = clock.now()
    message = Message(
        id=new_id("msg"),
        conversation_id=conversation.id,
        seq=seq,
        role=role,
        content=content,
        response_type=response_type,
        run_id=run_id,
        created_at=now,
    )
    conversation.updated_at = now
    db.add(message)
    db.commit()
    return message


def list_messages(db: Session, conversation_id: str) -> list[Message]:
    stmt = select(Message).where(Message.conversation_id == conversation_id).order_by(Message.seq)
    return list(db.scalars(stmt))


def recent_history(db: Session, conversation_id: str, turns: int) -> list[dict]:
    """The last `turns` exchanges (customer message + reply) as plain text for the agent."""
    messages = [m for m in list_messages(db, conversation_id) if m.role in ("customer", "assistant")]
    return [{"role": m.role, "content": m.content} for m in messages[-turns * 2 :]]


def message_to_dict(message: Message) -> dict:
    return {
        "id": message.id,
        "role": message.role,
        "content": message.content,
        "response_type": message.response_type,
        "run_id": message.run_id,
        "created_at": iso_utc(message.created_at),
    }
