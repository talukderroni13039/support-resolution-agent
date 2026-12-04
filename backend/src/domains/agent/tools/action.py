"""Write tools. None of them finishes anything by itself:

- `start_return` is staged; code runs it only after the customer confirms in chat.
- `request_refund` and `escalate_to_staff` create a ticket for staff; nothing is paid.

Each handler records what it did in `ctx.effects`, so the chat pipeline (not the model) decides the
run's outcome and what the customer is shown.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

from src.domains.agent.runner import RunContext
from src.domains.agent.tool_registry import OrderNumber, ToolError, ToolSpec
from src.domains.tickets.services import action_service
from src.domains.tickets.services.action_service import STAFF_REVIEW_BUSINESS_DAYS, ActionError


class StartReturnInput(BaseModel):
    order_number: OrderNumber = Field(description="The order number, 4 to 6 digits.")
    item_id: str = Field(description="The item_id from get_order.")
    reason: str = Field(
        min_length=2, max_length=300, description="Why the customer is returning it, in a few words."
    )


class RequestRefundInput(BaseModel):
    order_number: OrderNumber = Field(description="The order number, 4 to 6 digits.")
    item_id: str = Field(description="The item_id from get_order.")
    condition: Literal["damaged_on_arrival", "defective"] = Field(
        description="The same condition you passed to check_return_eligibility."
    )
    amount: float | None = Field(
        default=None, gt=0, description="The refund to propose. Leave out to propose the price paid."
    )
    reason: str = Field(min_length=5, max_length=500, description="What the customer reported, for staff.")


class EscalateInput(BaseModel):
    category: Literal["complaint", "exception", "other"] = Field(
        description="complaint: the customer is unhappy with service. exception: they ask for something "
        "the policy does not allow or cover. other: anything else that needs a person, for example a "
        "lost package."
    )
    summary: str = Field(
        min_length=10, max_length=800, description="What staff need to know, in plain words."
    )
    order_number: OrderNumber | None = Field(default=None, description="The order it is about, if any.")


def _as_tool_error(exc: ActionError) -> ToolError:
    return ToolError(exc.code, exc.hint)


def start_return(ctx: RunContext, args: StartReturnInput) -> dict:
    try:
        action = action_service.stage_return(
            ctx.db, ctx.clock, ctx.settings,
            customer_id=ctx.customer_id, conversation_id=ctx.conversation_id,
            order_number=args.order_number, item_id=args.item_id, reason=args.reason,
        )  # fmt: skip
    except ActionError as exc:
        raise _as_tool_error(exc) from exc
    ctx.effects.append({"type": "pending_action", "id": action.id})
    return {
        "status": "awaiting_customer_confirmation",
        "summary": action.summary,
        "note": "Nothing has been sent yet. Ask the customer to confirm with yes or no. On yes, the "
        "request goes to support staff, who email a prepaid label; the refund is paid after the shoes "
        "are received. Do not say the return has started.",
    }


def request_refund(ctx: RunContext, args: RequestRefundInput) -> dict:
    try:
        ticket, created = action_service.request_refund(
            ctx.db, ctx.clock, ctx.settings,
            customer_id=ctx.customer_id, customer_name=ctx.customer_name, conversation_id=ctx.conversation_id,
            order_number=args.order_number, item_id=args.item_id, condition=args.condition,
            amount=args.amount, reason=args.reason,
        )  # fmt: skip
    except ActionError as exc:
        raise _as_tool_error(exc) from exc
    ctx.effects.append({"type": "ticket", "ticket_number": ticket.ticket_number, "created": created})
    return {
        "status": "ticket_created" if created else "ticket_already_open",
        "ticket_number": ticket.ticket_number,
        "ticket_status": ticket.status,
        "proposed_refund": (ticket.proposed_action or {}).get("amount"),
        "note": ("" if created else "This ticket was already open; do not present it as new. ")
        + "No refund has been issued. Staff review the ticket, usually within "
        f"{STAFF_REVIEW_BUSINESS_DAYS} business days, and email the customer. Give the customer the "
        "ticket number.",
    }


def escalate_to_staff(ctx: RunContext, args: EscalateInput) -> dict:
    ticket = action_service.escalate(
        ctx.db, ctx.clock,
        customer_id=ctx.customer_id, customer_name=ctx.customer_name, conversation_id=ctx.conversation_id,
        category=args.category, summary=args.summary, order_number=args.order_number,
    )  # fmt: skip
    ctx.effects.append({"type": "ticket", "ticket_number": ticket.ticket_number, "created": True})
    return {
        "status": "ticket_created",
        "ticket_number": ticket.ticket_number,
        "ticket_status": ticket.status,
        "note": f"Staff review the ticket, usually within {STAFF_REVIEW_BUSINESS_DAYS} business days, and "
        "email the customer. Give the customer the ticket number.",
    }


TOOLS = [
    ToolSpec(
        name="start_return",
        description="Prepare a return request for one item. Use it only after "
        "check_return_eligibility returned route self_service_return. Nothing is sent by this call: "
        "it is held until the customer confirms in chat, and then it goes to support staff as a "
        "ticket. So afterwards ask the customer to confirm.",
        input_model=StartReturnInput,
        handler=start_return,
        is_write=True,
    ),
    ToolSpec(
        name="request_refund",
        description="Send a refund request to support staff as a ticket. Use it only after "
        "check_return_eligibility returned route staff_review (damage on arrival, or a defect inside "
        "the warranty). It never pays anything: staff approve or reject it. Returns the ticket number.",
        input_model=RequestRefundInput,
        handler=request_refund,
        is_write=True,
    ),
    ToolSpec(
        name="escalate_to_staff",
        description="Hand a case to support staff as a ticket when no money action applies: a "
        "complaint, a lost package, a request the policy does not cover, or the customer asks for a "
        "person. Do not use it for questions you can answer yourself. Returns the ticket number.",
        input_model=EscalateInput,
        handler=escalate_to_staff,
        is_write=True,
    ),
]
