"""Staff decisions on a ticket. Approval re-checks the rules before anything is executed."""

from __future__ import annotations

from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from src.core.clock import Clock
from src.core.database import new_id
from src.core.exceptions import ApiError, validation_error
from src.domains.orders.models import OrderItem
from src.domains.tickets.models import Refund, ReturnRecord, Ticket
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


# --- returns: the warehouse checks the parcel, and only then is a refund paid -------------------------

INSPECTION_RESULTS = ("received_ok", "received_not_ok", "not_received")
AWAITING_INSPECTION = "label_sent"


def inspect_return(
    db: Session, clock: Clock, ticket_number: str, staff_name: str, result: str, note: str | None
) -> Ticket:
    """Record what the warehouse found for a return the bot started.

    received_ok      -> refund of the price paid is recorded and the customer is emailed
    received_not_ok  -> no refund; the item is marked declined so it cannot be returned again
    not_received     -> no refund; the return is closed and the item goes back to normal
    """
    ticket = ticket_service.get_by_number(db, ticket_number)
    if ticket is None:
        raise ticket_not_found()
    record = db.scalar(select(ReturnRecord).where(ReturnRecord.ticket_id == ticket.id))
    if record is None:
        raise ApiError("NOT_A_RETURN", f"Ticket {ticket.ticket_number} has no return to inspect.", 409)
    if record.status != AWAITING_INSPECTION:
        raise ApiError(
            "RETURN_ALREADY_INSPECTED", f"This return was already closed as '{record.status}'.", 409
        )
    note = (note or "").strip()
    if result == "received_not_ok" and not note:
        raise validation_error("note: say what was wrong with the returned item.")

    item = db.get(OrderItem, record.order_item_id)
    product = f"{item.product.name} (size {item.size})"
    ticket_service.add_event(
        db, ticket, "staff", "return_inspected", {"by": staff_name, "result": result}, clock
    )

    if result == "received_ok":
        amount = item.unit_price * item.quantity  # always the price paid, never a typed-in amount
        already = db.scalar(select(Refund).where(Refund.order_item_id == item.id))
        if already is not None or item.return_status != "return_started":
            raise ApiError(
                "RULE_CHECK_FAILED", "This item has already been refunded or is not in a return.", 409
            )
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
        record.status = "received"
        item.return_status = "refunded"
        ticket_service.add_event(
            db, ticket, "staff", "refund_issued", {"amount": float(amount), "approved_by": staff_name}, clock
        )
        body = (
            f"We've received your {product} and it passed our check. A refund of ${amount:.2f} is on its way "
            "to your original payment method and usually appears within 5 to 7 business days."
        )
    elif result == "received_not_ok":
        record.status = "declined"
        item.return_status = "return_declined"
        ticket_service.add_event(
            db, ticket, "staff", "return_declined", {"by": staff_name, "note": note}, clock
        )
        body = (
            f"We've received your {product}, but it did not pass our check, so we can't refund it: {note} "
            "We'll send the pair back to you at no cost. Reply to this email if you think this is a mistake."
        )
    else:
        record.status = "not_received"
        item.return_status = "none"
        ticket_service.add_event(db, ticket, "staff", "return_not_received", {"by": staff_name}, clock)
        body = (
            f"We haven't received your {product} within 14 days of sending the label, so this return has "
            "been closed and no refund was paid. If you still want to return it and it is inside the "
            "return window, start a new return in chat."
        )

    ticket.resolution_note = note or None
    ticket.final_reply = body
    ticket.updated_at = clock.now()
    ticket_service.send_message(
        db, ticket.customer_id, ticket, f"Update on your return ({ticket.ticket_number})", body, clock
    )
    ticket_service.add_event(db, ticket, "system", "reply_sent", {"channel": "email"}, clock)
    db.commit()
    return ticket
