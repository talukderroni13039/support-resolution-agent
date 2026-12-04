"""Staff decisions on a ticket. One path for every return and refund:

    needs_staff --approve--> awaiting_return --shoes received, as described--> refunded
         |                        |--shoes not as described--> rejected
         |--reject--> rejected    |--never received----------> closed

A ticket with no item (a complaint, a lost package) has nothing to send back: approving it just sends
the reply and marks it `approved`. The rules are re-checked at every step, and money is recorded only
at the last one.
"""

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

AWAITING_RETURN = "awaiting_return"
INSPECTION_RESULTS = ("received_ok", "received_not_ok", "not_received")
REFUND_PAYOUT_DAYS = "5 to 7 business days"


def ticket_not_found() -> ApiError:
    return ApiError("TICKET_NOT_FOUND", "No ticket with that number.", 404)


def already_resolved(ticket: Ticket) -> ApiError:
    return ApiError(
        "TICKET_ALREADY_RESOLVED", f"Ticket {ticket.ticket_number} is already {ticket.status}.", 409
    )


def _get(db: Session, ticket_number: str) -> Ticket:
    ticket = ticket_service.get_by_number(db, ticket_number)
    if ticket is None:
        raise ticket_not_found()
    return ticket


def _open_ticket(db: Session, ticket_number: str) -> Ticket:
    ticket = _get(db, ticket_number)
    if ticket.status != ticket_service.OPEN_STATUS:
        raise already_resolved(ticket)
    return ticket


def _set_status(ticket: Ticket, status: str, staff_name: str, clock: Clock, final: bool) -> None:
    now = clock.now()
    ticket.status = status
    ticket.resolved_by = staff_name
    ticket.updated_at = now
    ticket.resolved_at = now if final else None


def _refund_amount(ticket: Ticket, item: OrderItem) -> Decimal:
    """The proposed refund, which may never be more than the price paid."""
    price_paid = item.unit_price * item.quantity
    amount = Decimal(str((ticket.proposed_action or {}).get("amount", price_paid)))
    if amount <= 0 or amount > price_paid:
        raise ApiError("RULE_CHECK_FAILED", "The refund is more than the price paid for the item.", 409)
    return amount


def approve(
    db: Session, clock: Clock, ticket_number: str, staff_name: str, final_reply: str | None
) -> Ticket:
    """Approve the request. For an item this emails a prepaid label and waits for the shoes; no money
    is recorded yet."""
    ticket = _open_ticket(db, ticket_number)
    reply = (final_reply or ticket.draft_reply or "").strip()
    if not reply:
        raise validation_error("final_reply: a reply to the customer is required to approve this ticket.")
    if final_reply and ticket.draft_reply and final_reply.strip() != ticket.draft_reply.strip():
        ticket_service.add_event(db, ticket, "staff", "reply_edited", {"by": staff_name}, clock)

    item = db.get(OrderItem, ticket.order_item_id) if ticket.order_item_id else None
    if item is not None:
        # Re-check the hard rules at the moment of approval.
        if item.return_status != "none":
            raise ApiError("RULE_CHECK_FAILED", "This item is already in a return or has been refunded.", 409)
        _refund_amount(ticket, item)
        order_number = ticket.order_id.removeprefix("ord_") if ticket.order_id else "order"
        label_code = f"RL-{order_number}-{item.id.split('_')[-1]}"
        db.add(
            ReturnRecord(
                id=new_id("ret"),
                order_item_id=item.id,
                ticket_id=ticket.id,
                reason=ticket.summary[:200],
                label_code=label_code,
                status="label_sent",
                created_at=clock.now(),
            )  # fmt: skip
        )
        item.return_status = "return_started"
        reply = f"{reply}\n\nYour prepaid return label: {label_code}."
        _set_status(ticket, AWAITING_RETURN, staff_name, clock, final=False)
        ticket_service.add_event(db, ticket, "staff", "approved", {"by": staff_name}, clock)
        ticket_service.add_event(db, ticket, "system", "label_sent", {"label_code": label_code}, clock)
    else:
        _set_status(ticket, "approved", staff_name, clock, final=True)
        ticket_service.add_event(db, ticket, "staff", "approved", {"by": staff_name}, clock)

    ticket.final_reply = reply
    ticket_service.send_message(
        db, ticket.customer_id, ticket, f"Update on your request ({ticket.ticket_number})", reply, clock
    )
    ticket_service.add_event(db, ticket, "system", "reply_sent", {"channel": "email"}, clock)
    db.commit()
    return ticket


def reject(
    db: Session, clock: Clock, ticket_number: str, staff_name: str, note: str, final_reply: str
) -> Ticket:
    """Decline the request at review. Nothing is sent back and nothing is refunded."""
    ticket = _open_ticket(db, ticket_number)
    _set_status(ticket, "rejected", staff_name, clock, final=True)
    ticket.final_reply = final_reply.strip()
    ticket.resolution_note = note.strip()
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


def inspect_return(
    db: Session, clock: Clock, ticket_number: str, staff_name: str, result: str, note: str | None
) -> Ticket:
    """Record what arrived. This is the only place a refund is written.

    received_ok      -> refund recorded, confirmation emailed, ticket `refunded`
    received_not_ok  -> no refund, ticket `rejected`, the item cannot be returned again
    not_received     -> no refund, ticket `closed`, the item goes back to normal
    """
    ticket = _get(db, ticket_number)
    record = db.scalar(select(ReturnRecord).where(ReturnRecord.ticket_id == ticket.id))
    if ticket.status != AWAITING_RETURN or record is None or record.status != "label_sent":
        raise ApiError(
            "NOT_AWAITING_RETURN",
            f"Ticket {ticket.ticket_number} is {ticket.status}; only a ticket waiting for shoes "
            "can be inspected.",
            409,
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
        amount = _refund_amount(ticket, item)
        if db.scalar(select(Refund).where(Refund.order_item_id == item.id)) is not None:
            raise ApiError("RULE_CHECK_FAILED", "This item has already been refunded.", 409)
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
        _set_status(ticket, "refunded", staff_name, clock, final=True)
        ticket_service.add_event(
            db, ticket, "staff", "refund_issued", {"amount": float(amount), "approved_by": staff_name}, clock
        )
        body = (
            f"We've received your {product} and it passed our check. A refund of ${amount:.2f} has been sent "
            f"to your original payment method and usually appears within {REFUND_PAYOUT_DAYS}."
        )
    elif result == "received_not_ok":
        record.status = "declined"
        item.return_status = "return_declined"
        _set_status(ticket, "rejected", staff_name, clock, final=True)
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
        _set_status(ticket, "closed", staff_name, clock, final=True)
        ticket_service.add_event(db, ticket, "staff", "return_not_received", {"by": staff_name}, clock)
        body = (
            f"We haven't received your {product} within 14 days of sending the label, so this request has "
            "been closed and no refund was paid. If you still need help, start a new chat with us."
        )

    ticket.resolution_note = note or ticket.resolution_note
    ticket.final_reply = body
    ticket_service.send_message(
        db, ticket.customer_id, ticket, f"Update on your return ({ticket.ticket_number})", body, clock
    )
    ticket_service.add_event(db, ticket, "system", "reply_sent", {"channel": "email"}, clock)
    db.commit()
    return ticket
