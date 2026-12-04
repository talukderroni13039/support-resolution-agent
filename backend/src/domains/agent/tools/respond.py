"""The terminal tool: ends the run with a typed outcome (spec section 5.2)."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

from src.domains.agent.runner import RunContext
from src.domains.agent.tool_registry import ToolSpec

RESPOND_TOOL_NAME = "respond"


class RespondInput(BaseModel):
    # `message` comes first so the model writes the reply and then classifies what it wrote.
    message: str = Field(min_length=1, max_length=2000, description="The reply shown to the customer.")
    outcome: Literal[
        "answered",
        "confirmation_requested",
        "ticket_created",
        "needs_clarification",
        "not_found",
        "cannot_complete",
        "out_of_scope",
    ] = Field(
        description="Classify the message you just wrote. confirmation_requested: you called "
        "start_return this turn and the message asks the customer to confirm. ticket_created: you "
        "called request_refund or escalate_to_staff this turn and the message gives the ticket "
        "number. needs_clarification: the message asks "
        "the customer a question you need answered before you can help (which order, which item, "
        "the item's condition), even if it also shares some facts. answered: the message fully "
        "answers from tool results, including explaining that something is not eligible or not "
        "possible. not_found: a tool reported that the order does not exist on this customer's "
        "account. cannot_complete: a lookup kept failing. out_of_scope: the customer's message is "
        "not about StepUp Shoes orders, shipping, returns, refunds, or policies."
    )
    reason_code: str | None = Field(
        default=None,
        description="Optional short code for the reason, for example the rule_code from "
        "check_return_eligibility (WITHIN_WINDOW, FINAL_SALE, WINDOW_EXPIRED).",
    )


def respond(_: RunContext, args: RespondInput) -> dict:
    return {"status": "sent", "outcome": args.outcome}


TOOLS = [
    ToolSpec(
        name=RESPOND_TOOL_NAME,
        description="Send your final reply to the customer and end this turn. Always finish by "
        "calling this tool exactly once; it is the only way a reply reaches the customer.",
        input_model=RespondInput,
        handler=respond,
        is_terminal=True,
    ),
]
