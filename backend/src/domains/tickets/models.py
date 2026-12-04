"""Support data created by actions (spec section 8.2): pending actions, tickets and their audit
trail, and the mock "effects" (returns, refunds, outbound messages)."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal

from sqlalchemy import JSON, DateTime, ForeignKey, Numeric, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from src.core.database import Base


class PendingAction(Base):
    """A write the agent proposed and code is holding until the customer confirms in chat."""

    __tablename__ = "pending_actions"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    conversation_id: Mapped[str] = mapped_column(ForeignKey("conversations.id"))
    tool: Mapped[str] = mapped_column(String)  # start_return
    input: Mapped[dict] = mapped_column(JSON)  # validated tool arguments
    summary: Mapped[str] = mapped_column(Text)  # code-generated, shown to the customer
    status: Mapped[str] = mapped_column(String, default="pending")  # pending, confirmed, cancelled, expired
    created_at: Mapped[datetime] = mapped_column(DateTime)
    expires_at: Mapped[datetime] = mapped_column(DateTime)


class Ticket(Base):
    __tablename__ = "tickets"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    ticket_number: Mapped[str] = mapped_column(String, unique=True)  # T-0501
    conversation_id: Mapped[str | None] = mapped_column(ForeignKey("conversations.id"), nullable=True)
    customer_id: Mapped[str] = mapped_column(ForeignKey("customers.id"))
    order_id: Mapped[str | None] = mapped_column(ForeignKey("orders.id"), nullable=True)
    order_item_id: Mapped[str | None] = mapped_column(ForeignKey("order_items.id"), nullable=True)
    # return, refund, damaged_item, warranty, exception, complaint, system_failure, other
    type: Mapped[str] = mapped_column(String)
    status: Mapped[str] = mapped_column(String)  # resolved_by_bot, needs_staff, approved, rejected
    summary: Mapped[str] = mapped_column(Text)
    proposed_action: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    draft_reply: Mapped[str | None] = mapped_column(Text, nullable=True)
    final_reply: Mapped[str | None] = mapped_column(Text, nullable=True)
    resolution_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    resolved_by: Mapped[str | None] = mapped_column(String, nullable=True)  # staff name, or "bot"
    created_at: Mapped[datetime] = mapped_column(DateTime)
    updated_at: Mapped[datetime] = mapped_column(DateTime)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    events: Mapped[list[TicketEvent]] = relationship(back_populates="ticket", order_by="TicketEvent.seq")


class TicketEvent(Base):
    """Audit trail: who did what to a ticket, in order."""

    __tablename__ = "ticket_events"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    ticket_id: Mapped[str] = mapped_column(ForeignKey("tickets.id"))
    seq: Mapped[int] = mapped_column(default=0)
    actor: Mapped[str] = mapped_column(String)  # bot, staff, system
    event: Mapped[str] = mapped_column(
        String
    )  # created, approved, rejected, reply_edited, refund_issued, ...
    detail: Mapped[dict] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime)

    ticket: Mapped[Ticket] = relationship(back_populates="events")


class ReturnRecord(Base):
    __tablename__ = "returns"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    order_item_id: Mapped[str] = mapped_column(ForeignKey("order_items.id"))
    ticket_id: Mapped[str] = mapped_column(ForeignKey("tickets.id"))
    reason: Mapped[str] = mapped_column(Text)
    label_code: Mapped[str] = mapped_column(String)
    status: Mapped[str] = mapped_column(String, default="label_sent")  # label_sent, received
    created_at: Mapped[datetime] = mapped_column(DateTime)


class Refund(Base):
    """A mock refund. Rows exist only after a staff member approves a ticket."""

    __tablename__ = "refunds"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    order_item_id: Mapped[str] = mapped_column(ForeignKey("order_items.id"))
    ticket_id: Mapped[str] = mapped_column(ForeignKey("tickets.id"))
    amount: Mapped[Decimal] = mapped_column(Numeric(10, 2))
    approved_by: Mapped[str] = mapped_column(String)
    created_at: Mapped[datetime] = mapped_column(DateTime)


class OutboundMessage(Base):
    """A mock email. Nothing is sent anywhere; the row is the record."""

    __tablename__ = "outbound_messages"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    customer_id: Mapped[str] = mapped_column(ForeignKey("customers.id"))
    ticket_id: Mapped[str | None] = mapped_column(ForeignKey("tickets.id"), nullable=True)
    channel: Mapped[str] = mapped_column(String, default="email")
    subject: Mapped[str] = mapped_column(String)
    body: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime)
