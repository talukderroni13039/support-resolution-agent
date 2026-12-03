"""The terminal tool: ends the run with a typed outcome (spec section 5.2)."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

from src.domains.agent.runner import RunContext
from src.domains.agent.tool_registry import ToolSpec

RESPOND_TOOL_NAME = "respond"


class RespondInput(BaseModel):
    outcome: Literal["answered", "needs_clarification", "not_found", "cannot_complete", "out_of_scope"] = (
        Field(
            description="answered: the question is answered from tool results. needs_clarification: a "
            "detail is missing (which order, which item, the item's condition). not_found: the order or "
            "information does not exist for this customer. cannot_complete: a lookup kept failing. "
            "out_of_scope: the message is not about StepUp Shoes orders, returns, refunds, or policies."
        )
    )
    message: str = Field(min_length=1, max_length=2000, description="The reply shown to the customer.")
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
