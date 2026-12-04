"""Staff decisions on a ticket. Approval re-checks the rules before anything is executed."""

from __future__ import annotations

from decimal import Decimal

from sqlalchemy.orm import Session

from src.core.clock import Clock
from src.core.database import new_id
from src.core.exceptions import ApiError, validation_error
from src.domains.orders.models import OrderItem
from src.domains.tickets.models import Refund, Ticket
from src.domains.tickets.services import ticket_service


def ticket_not_found() -> ApiError:
    return ApiError("TICKET_NOT_FOUND", "No ticket with that number.", 404)


def already_resolved(ticket: Ticket) -> ApiError:
    return ApiError(
        "TICKET_ALREADY_RESOLVED", f"Ticket {ticket.ticket_number} is already {ticket.status}.", 409
    )


def _open_ticket(db: Session, ticket_number: str) -> Ticket:
    ticket = ticket_service.get_by_number(db, ticket_number)
    if ticket is None:
        raise ticket_not_found()
    if ticket.status != ticket_service.OPEN_STATUS:
        raise already_resolved(ticket)
    return ticket


def _resolve(
    ticket: Ticket, status: str, staff_name: str, reply: str, note: str | None, clock: Clock
) -> None:
    now = clock.now()
    ticket.status = status
    ticket.final_reply = reply
    ticket.resolution_note = note
    ticket.resolved_by = staff_name
    ticket.resolved_at = now
    ticket.updated_at = now


def approve(
    db: Session, clock: Clock, ticket_number: str, staff_name: str, final_reply: str | None
) -> Ticket:
    """Execute the proposal (a mock refund, when there is one) and send the reply."""
    ticket = _open_ticket(db, ticket_number)
    reply = (final_reply or ticket.draft_reply or "").strip()
    if not reply:
        raise validation_error("final_reply: a reply to the customer is required to approve this ticket.")

    proposal = ticket.proposed_action or {}
    if proposal.get("action") == "refund":
        item = db.get(OrderItem, ticket.order_item_id) if ticket.order_item_id else None
        amount = Decimal(str(proposal.get("amount", 0)))
        # Re-check the hard rules at the moment of execution.
        if item is None:
            raise ApiError("RULE_CHECK_FAILED", "The ticket has no order item to refund.", 409)
        if item.return_status in ("refunded", "returned"):
            raise ApiError("RULE_CHECK_FAILED", "This item has already been returned or refunded.", 409)
        if amount <= 0 or amount > item.unit_price * item.quantity:
            raise ApiError("RULE_CHECK_FAILED", "The refund is more than the price paid for the item.", 409)
        db.add(
            Refund(
                id=new_id("rfd"),
                order_item_id=item.id,
                ticket_id=ticket.id,
                amount=amount,
                approved_by=staff_name,
                created_at=clock.now(),
            )  # fmt: skip
        )
        item.return_status = "refunded"
        ticket_service.add_event(
            db, ticket, "staff", "refund_issued", {"amount": float(amount), "approved_by": staff_name}, clock
        )

    if final_reply and ticket.draft_reply and final_reply.strip() != ticket.draft_reply.strip():
        ticket_service.add_event(db, ticket, "staff", "reply_edited", {"by": staff_name}, clock)
    _resolve(ticket, "approved", staff_name, reply, None, clock)
    ticket_service.add_event(db, ticket, "staff", "approved", {"by": staff_name}, clock)
    ticket_service.send_message(
        db, ticket.customer_id, ticket, f"Update on your request ({ticket.ticket_number})", reply, clock
    )
    ticket_service.add_event(db, ticket, "system", "reply_sent", {"channel": "email"}, clock)
    db.commit()
    return ticket


def reject(
    db: Session, clock: Clock, ticket_number: str, staff_name: str, note: str, final_reply: str
) -> Ticket:
    """Record the note and send the decline reply. Nothing is refunded."""
    ticket = _open_ticket(db, ticket_number)
    _resolve(ticket, "rejected", staff_name, final_reply.strip(), note.strip(), clock)
    ticket_service.add_event(db, ticket, "staff", "rejected", {"by": staff_name, "note": note.strip()}, clock)
    ticket_service.send_message(
        db,
        ticket.customer_id,
        ticket,
        f"Update on your request ({ticket.ticket_number})",
        final_reply.strip(),
        clock,
    )
    ticket_service.add_event(db, ticket, "system", "reply_sent", {"channel": "email"}, clock)
    db.commit()
    return ticket
