"""What the action tools do once code allows them to run.

The model proposes; this code decides. Every function here re-checks the business rules itself,
so a wrong or manipulated tool call cannot start a return or propose a refund the rules do not allow.
"""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from src.core.clock import Clock
from src.core.config import Settings
from src.core.database import new_id
from src.domains.chat.models import Conversation
from src.domains.orders import repositories as order_repositories
from src.domains.orders.models import Order, OrderItem
from src.domains.orders.services import order_service
from src.domains.orders.services.eligibility_service import EligibilityLimits, EligibilityResult
from src.domains.tickets.models import PendingAction, ReturnRecord, Ticket
from src.domains.tickets.services import ticket_service

STAFF_REVIEW_BUSINESS_DAYS = 2
REFUND_PAYOUT_DAYS = "5 to 7 business days"


class ActionError(Exception):
    """An action the rules do not allow. Carries a code and a hint the model can act on."""

    def __init__(self, code: str, hint: str) -> None:
        super().__init__(code)
        self.code = code
        self.hint = hint


def limits_from(settings: Settings) -> EligibilityLimits:
    return EligibilityLimits(
        return_window_days=settings.return_window_days,
        damage_report_days=settings.damage_report_days,
        warranty_days=settings.warranty_days,
    )


def _load_item(db: Session, customer_id: str, order_number: str, item_id: str) -> tuple[Order, OrderItem]:
    order = order_repositories.get_order_for_customer(db, customer_id, order_number)
    item = next((i for i in order.items if i.id == item_id), None) if order else None
    if order is None or item is None:
        raise ActionError(
            "ORDER_OR_ITEM_NOT_FOUND",
            "That order and item do not exist for this customer. Call get_order first and use an item_id "
            "from its result.",
        )
    return order, item


def _eligibility(
    db: Session,
    customer_id: str,
    order_number: str,
    item_id: str,
    condition: str,
    clock: Clock,
    settings: Settings,
) -> EligibilityResult:
    return order_service.evaluate_return(
        db,
        customer_id,
        order_number,
        item_id,
        condition,
        clock.now().date(),
        limits_from(settings),  # type: ignore[arg-type]
    )


def describe_item(item: OrderItem, order: Order) -> str:
    return f"{item.product.name} (size {item.size}), order {order.order_number}"


# --- start_return: staged, then run after the customer confirms -------------------------------------


def stage_return(
    db: Session,
    clock: Clock,
    settings: Settings,
    *,
    customer_id: str,
    conversation_id: str | None,
    order_number: str,
    item_id: str,
    reason: str,
) -> PendingAction:
    """Hold a return until the customer says yes. Nothing is created except the pending action."""
    if conversation_id is None:
        raise ActionError(
            "NO_CONVERSATION", "Actions need a chat session. Tell the customer you cannot do this here."
        )
    order, item = _load_item(db, customer_id, order_number, item_id)
    result = _eligibility(db, customer_id, order_number, item_id, "unworn", clock, settings)
    if result.route != "self_service_return":
        raise ActionError(
            "NOT_ELIGIBLE_FOR_RETURN",
            f"This item cannot be returned by self-service (rule {result.rule_code}). Do not start a "
            "return. Explain the reason to the customer.",
        )
    # A new request replaces whatever was waiting in this conversation.
    for old in active_pending(db, conversation_id):
        old.status = "cancelled"
    now = clock.now()
    action = PendingAction(
        id=new_id("pa"),
        conversation_id=conversation_id,
        tool="start_return",
        input={"order_number": order.order_number, "item_id": item.id, "reason": reason},
        summary=f"Start a return for {describe_item(item, order)}",
        status="pending",
        created_at=now,
        expires_at=now + timedelta(minutes=settings.pending_action_ttl_minutes),
    )
    db.add(action)
    db.commit()
    return action


def active_pending(db: Session, conversation_id: str) -> list[PendingAction]:
    stmt = select(PendingAction).where(
        PendingAction.conversation_id == conversation_id, PendingAction.status == "pending"
    )
    return list(db.scalars(stmt))


def get_pending(db: Session, conversation_id: str, clock: Clock) -> PendingAction | None:
    """The action waiting for confirmation, if it has not expired."""
    current = None
    for action in active_pending(db, conversation_id):
        if action.expires_at <= clock.now():
            action.status = "expired"
        else:
            current = action
    db.commit()
    return current


def cancel_pending(db: Session, action: PendingAction) -> None:
    action.status = "cancelled"
    db.commit()


def confirm_return(db: Session, clock: Clock, settings: Settings, action: PendingAction) -> Ticket:
    """The customer confirmed: create the return, the label email, and a ticket resolved by the bot."""
    conversation = db.get(Conversation, action.conversation_id)
    args = action.input
    order, item = _load_item(db, conversation.customer_id, args["order_number"], args["item_id"])
    # Re-check: the facts may have changed since the action was staged.
    result = _eligibility(
        db, conversation.customer_id, order.order_number, item.id, "unworn", clock, settings
    )
    if result.route != "self_service_return":
        action.status = "cancelled"
        db.commit()
        raise ActionError(
            "NOT_ELIGIBLE_FOR_RETURN", f"The item is no longer eligible (rule {result.rule_code})."
        )

    label_code = f"RL-{order.order_number}-{item.id.split('_')[-1]}"
    ticket = ticket_service.create_ticket(
        db,
        clock,
        customer_id=conversation.customer_id,
        conversation_id=conversation.id,
        type="return",
        status="resolved_by_bot",
        summary=f"Self-service return started for {describe_item(item, order)}. Reason: {args['reason']}. "
        f"Delivered {result.days_since_delivery} days ago, inside the {result.window_days}-day window.",
        order_id=order.id,
        order_item_id=item.id,
        proposed_action={"action": "return", "refund_on_receipt": result.refund_amount},
        resolved_by="bot",
    )
    db.add(
        ReturnRecord(
            id=new_id("ret"),
            order_item_id=item.id,
            ticket_id=ticket.id,
            reason=args["reason"],
            label_code=label_code,
            status="label_sent",
            created_at=clock.now(),
        )  # fmt: skip
    )
    item.return_status = "return_started"
    ticket_service.send_message(
        db,
        conversation.customer_id,
        ticket,
        subject=f"Your return label for order {order.order_number} ({ticket.ticket_number})",
        body=f"Here is your prepaid return label {label_code} for the {item.product.name} "
        f"(size {item.size}). "
        "Drop the parcel at any carrier location within 14 days. Your refund is paid after the warehouse "
        "receives and checks the shoes.",
        clock=clock,
    )
    ticket_service.add_event(db, ticket, "bot", "return_started", {"label_code": label_code}, clock)
    ticket_service.add_event(
        db, ticket, "system", "reply_sent", {"channel": "email", "kind": "return_label"}, clock
    )
    action.status = "confirmed"
    db.commit()
    return ticket


# --- request_refund and escalate_to_staff: tickets for staff, nothing is paid -------------------------


def refund_draft_reply(customer_name: str, item: OrderItem, order: Order, amount: float) -> str:
    first_name = customer_name.split()[0]
    return (
        f"Hi {first_name}, we've reviewed your report about the {item.product.name} from order "
        f"{order.order_number} and approved a refund of ${amount:.2f}. It goes back to your original "
        f"payment method and usually appears within {REFUND_PAYOUT_DAYS}. We'll also email a prepaid label "
        "so you can send the pair back at no cost. We're sorry for the trouble."
    )


def request_refund(
    db: Session,
    clock: Clock,
    settings: Settings,
    *,
    customer_id: str,
    customer_name: str,
    conversation_id: str | None,
    order_number: str,
    item_id: str,
    condition: str,
    amount: float | None,
    reason: str,
) -> tuple[Ticket, bool]:
    """Create a `needs_staff` ticket proposing a refund. Returns (ticket, created). No money moves."""
    order, item = _load_item(db, customer_id, order_number, item_id)
    result = _eligibility(db, customer_id, order_number, item_id, condition, clock, settings)
    if result.route != "staff_review":
        raise ActionError(
            "NOT_ELIGIBLE_FOR_REFUND_REVIEW",
            f"The rules do not send this to staff for a refund (rule {result.rule_code}). Do not request "
            "a refund. Explain the reason to the customer.",
        )
    price_paid = float(item.unit_price * item.quantity)
    amount = price_paid if amount is None else float(amount)
    if amount <= 0 or Decimal(str(amount)) > Decimal(str(price_paid)):
        raise ActionError(
            "AMOUNT_EXCEEDS_PRICE_PAID",
            f"A refund can never be more than the price paid for the item, which is {price_paid:.2f}. "
            "Call request_refund again with an amount up to that.",
        )
    existing = ticket_service.find_open_ticket_for_item(db, item.id)
    if existing:
        return existing, False

    ticket_type = "damaged_item" if result.rule_code == "DAMAGED_ON_ARRIVAL" else "warranty"
    ticket = ticket_service.create_ticket(
        db,
        clock,
        customer_id=customer_id,
        conversation_id=conversation_id,
        type=ticket_type,
        status="needs_staff",
        summary=f"{describe_item(item, order)}: {reason} Reported {result.days_since_delivery} days after "
        f"delivery, inside the {result.window_days}-day window (rule {result.rule_code}). "
        f"Price paid ${price_paid:.2f}.",
        order_id=order.id,
        order_item_id=item.id,
        proposed_action={"action": "refund", "amount": round(amount, 2)},
        draft_reply=refund_draft_reply(customer_name, item, order, amount),
    )
    db.commit()
    return ticket, True


ESCALATION_TYPES = ("complaint", "exception", "other")


def escalate(
    db: Session,
    clock: Clock,
    *,
    customer_id: str,
    customer_name: str,
    conversation_id: str | None,
    category: str,
    summary: str,
    order_number: str | None,
) -> Ticket:
    """Create a `needs_staff` ticket with no money action."""
    order = order_repositories.get_order_for_customer(db, customer_id, order_number) if order_number else None
    ticket = ticket_service.create_ticket(
        db,
        clock,
        customer_id=customer_id,
        conversation_id=conversation_id,
        type=category if category in ESCALATION_TYPES else "other",
        status="needs_staff",
        summary=summary,
        order_id=order.id if order else None,
        draft_reply=f"Hi {customer_name.split()[0]}, thank you for your patience. We've looked into your "
        "request and here is what we found: ",
    )
    db.commit()
    return ticket
