"""Tickets: created only by action tools, read by the Staff tab."""

from __future__ import annotations

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from src.core.clock import Clock, iso_utc
from src.core.database import new_id
from src.core.exceptions import ApiError
from src.core.retry import TransientError, retry_call
from src.domains.chat.services import conversation_service
from src.domains.orders.models import Customer, Order, OrderItem
from src.domains.orders.services.eligibility_service import days_since
from src.domains.tickets.models import OutboundMessage, Refund, ReturnRecord, Ticket, TicketEvent
from src.llm import fault_injection

FIRST_TICKET_NUMBER = 501
OPEN_STATUS = "needs_staff"


def add_event(db: Session, ticket: Ticket, actor: str, event: str, detail: dict, clock: Clock) -> None:
    seq = (
        db.scalar(select(func.count()).select_from(TicketEvent).where(TicketEvent.ticket_id == ticket.id))
        or 0
    )
    db.add(
        TicketEvent(
            id=new_id("evt"),
            ticket_id=ticket.id,
            seq=seq,
            actor=actor,
            event=event,
            detail=detail,
            created_at=clock.now(),
        )  # fmt: skip
    )
    db.flush()


def send_message(
    db: Session, customer_id: str, ticket: Ticket | None, subject: str, body: str, clock: Clock
) -> OutboundMessage:
    """Record a mock email to the customer. The send is retried with backoff like any outside call;
    if it still fails the caller's transaction is rolled back, so nothing is half-done."""

    def deliver() -> None:
        fault = fault_injection.current().take("email")
        if fault:
            raise TransientError(f"injected fault: email {fault}")

    try:
        retry_call(deliver)
    except TransientError as exc:
        raise ApiError(
            "EMAIL_FAILED",
            "The email to the customer could not be sent. Nothing was changed; try again.",
            502,
        ) from exc
    message = OutboundMessage(
        id=new_id("out"),
        customer_id=customer_id,
        ticket_id=ticket.id if ticket else None,
        channel="email",
        subject=subject,
        body=body,
        created_at=clock.now(),
    )
    db.add(message)
    db.flush()
    return message


def create_ticket(
    db: Session,
    clock: Clock,
    *,
    customer_id: str,
    conversation_id: str | None,
    type: str,
    status: str,
    summary: str,
    order_id: str | None = None,
    order_item_id: str | None = None,
    proposed_action: dict | None = None,
    draft_reply: str | None = None,
    resolved_by: str | None = None,
) -> Ticket:
    count = db.scalar(select(func.count()).select_from(Ticket)) or 0
    now = clock.now()
    ticket = Ticket(
        id=new_id("tkt"),
        ticket_number=f"T-{FIRST_TICKET_NUMBER + count:04d}",
        conversation_id=conversation_id,
        customer_id=customer_id,
        order_id=order_id,
        order_item_id=order_item_id,
        type=type,
        status=status,
        summary=summary,
        proposed_action=proposed_action,
        draft_reply=draft_reply,
        resolved_by=resolved_by,
        created_at=now,
        updated_at=now,
        resolved_at=now if status != OPEN_STATUS else None,
    )
    db.add(ticket)
    db.flush()
    add_event(db, ticket, "bot", "created", {"type": type, "status": status}, clock)
    return ticket


def system_failure_ticket(
    db: Session, clock: Clock, *, customer_id: str, customer_name: str, conversation_id: str, summary: str
) -> tuple[Ticket, bool]:
    """A `needs_staff` ticket for a chat turn the assistant could not finish. (ticket, created).

    One per conversation while it is open, so a run of failures does not flood the staff queue.
    """
    stmt = select(Ticket).where(
        Ticket.conversation_id == conversation_id,
        Ticket.type == "system_failure",
        Ticket.status == OPEN_STATUS,
    )
    existing = db.scalars(stmt).first()
    if existing is not None:
        return existing, False
    ticket = create_ticket(
        db,
        clock,
        customer_id=customer_id,
        conversation_id=conversation_id,
        type="system_failure",
        status=OPEN_STATUS,
        summary=summary,
        draft_reply=f"Hi {customer_name.split()[0]}, sorry that our chat assistant could not finish your "
        "request. We've looked into it and here is what we found: ",
    )
    db.commit()
    return ticket, True


def find_open_ticket_for_item(db: Session, order_item_id: str) -> Ticket | None:
    stmt = select(Ticket).where(Ticket.order_item_id == order_item_id, Ticket.status == OPEN_STATUS)
    return db.scalars(stmt).first()


def get_by_number(db: Session, ticket_number: str) -> Ticket | None:
    return db.scalar(select(Ticket).where(Ticket.ticket_number == ticket_number.strip().upper()))


def ticket_brief(ticket: Ticket) -> dict:
    return {"ticket_number": ticket.ticket_number, "type": ticket.type, "status": ticket.status}


def ticket_row(db: Session, ticket: Ticket) -> dict:
    customer = db.get(Customer, ticket.customer_id)
    order = db.get(Order, ticket.order_id) if ticket.order_id else None
    return_status = db.scalar(select(ReturnRecord.status).where(ReturnRecord.ticket_id == ticket.id))
    return {
        **ticket_brief(ticket),
        "return_status": return_status,  # label_sent, received, declined, not_received, or None
        "summary": ticket.summary,
        "customer": {"id": customer.id, "name": customer.name, "email": customer.email},
        "order_number": order.order_number if order else None,
        "proposed_action": ticket.proposed_action,
        "resolved_by": ticket.resolved_by,
        "created_at": iso_utc(ticket.created_at),
        "resolved_at": iso_utc(ticket.resolved_at),
    }


def list_tickets(db: Session, status: str | None = None) -> list[dict]:
    stmt = select(Ticket).order_by(Ticket.created_at.desc(), Ticket.ticket_number.desc())
    if status:
        stmt = stmt.where(Ticket.status == status)
    return [ticket_row(db, t) for t in db.scalars(stmt)]


def ticket_detail(db: Session, ticket: Ticket, clock: Clock) -> dict:
    """Everything staff need to decide: summary, order facts, conversation, proposal, draft, events."""
    order = db.get(Order, ticket.order_id) if ticket.order_id else None
    item = db.get(OrderItem, ticket.order_item_id) if ticket.order_item_id else None
    order_facts = None
    if order:
        order_facts = {
            "order_number": order.order_number,
            "status": order.status,
            "placed_at": iso_utc(order.placed_at),
            "delivered_at": iso_utc(order.delivered_at),
            "days_since_delivery": days_since(order.delivered_at, clock.now().date()),
            "item": (
                {
                    "item_id": item.id,
                    "product": item.product.name,
                    "size": item.size,
                    "quantity": item.quantity,
                    "price_paid": float(item.unit_price * item.quantity),
                    "is_final_sale": item.is_final_sale,
                    "return_status": item.return_status,
                }
                if item
                else None
            ),
        }
    conversation = (
        [
            conversation_service.message_to_dict(m)
            for m in conversation_service.list_messages(db, ticket.conversation_id)
        ]
        if ticket.conversation_id
        else []
    )
    refunds = db.scalars(select(Refund).where(Refund.ticket_id == ticket.id)).all()
    returns = db.scalars(select(ReturnRecord).where(ReturnRecord.ticket_id == ticket.id)).all()
    emails = db.scalars(
        select(OutboundMessage)
        .where(OutboundMessage.ticket_id == ticket.id)
        .order_by(OutboundMessage.created_at)
    ).all()
    return {
        **ticket_row(db, ticket),
        "draft_reply": ticket.draft_reply,
        "final_reply": ticket.final_reply,
        "resolution_note": ticket.resolution_note,
        "order": order_facts,
        "conversation": conversation,
        "refunds": [
            {"amount": float(r.amount), "approved_by": r.approved_by, "created_at": iso_utc(r.created_at)}
            for r in refunds
        ],
        "returns": [{"label_code": r.label_code, "status": r.status, "reason": r.reason} for r in returns],
        "outbound_messages": [
            {"subject": m.subject, "body": m.body, "created_at": iso_utc(m.created_at)} for m in emails
        ],
        "events": [
            {"actor": e.actor, "event": e.event, "detail": e.detail, "created_at": iso_utc(e.created_at)}
            for e in ticket.events
        ],
    }
