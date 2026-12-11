"""Order tools: thin adapters over the order services. The customer always comes from the run context."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

from src.domains.agent.runner import RunContext
from src.domains.agent.tool_registry import OrderNumber, ToolError, ToolSpec
from src.domains.orders.services import order_service
from src.domains.orders.services.eligibility_service import EligibilityLimits
from src.llm import fault_injection

ORDER_NOT_FOUND_HINT = (
    "No order with that number exists for this customer. Do not guess its contents. Ask the customer "
    "to check the order number, or call list_customer_orders to see their orders."
)


class NoInput(BaseModel):
    pass


class OrderInput(BaseModel):
    order_number: OrderNumber = Field(description="The order number, 4 to 6 digits, for example 1042.")


class EligibilityInput(BaseModel):
    order_number: OrderNumber = Field(description="The order number, 4 to 6 digits.")
    item_id: str = Field(description="The item_id from get_order, for example itm_17.")
    condition: Literal["unworn", "worn", "defective", "damaged_on_arrival"] = Field(
        description="What the customer says about the item: unworn, worn, defective (a fault that "
        "appeared with use), or damaged_on_arrival."
    )


def _order_lookup_fault() -> None:
    """`FAULTS=order_lookup:error` makes the order database fail, to test the error path."""
    if fault_injection.current().take("order_lookup"):
        raise RuntimeError("injected fault: order lookup failed")


def list_customer_orders(ctx: RunContext, _: NoInput) -> dict:
    _order_lookup_fault()
    today = ctx.clock.now().date()
    return {"orders": order_service.list_orders(ctx.db, ctx.customer_id, today)}


def get_order(ctx: RunContext, args: OrderInput) -> dict:
    _order_lookup_fault()
    detail = order_service.get_order_detail(
        ctx.db, ctx.customer_id, args.order_number, ctx.clock.now().date()
    )
    if detail is None:
        raise ToolError("ORDER_NOT_FOUND", ORDER_NOT_FOUND_HINT)
    return detail


def check_return_eligibility(ctx: RunContext, args: EligibilityInput) -> dict:
    limits = EligibilityLimits(
        return_window_days=ctx.settings.return_window_days,
        damage_report_days=ctx.settings.damage_report_days,
        warranty_days=ctx.settings.warranty_days,
    )
    result = order_service.evaluate_return(
        ctx.db,
        ctx.customer_id,
        args.order_number,
        args.item_id,
        args.condition,
        ctx.clock.now().date(),
        limits,
    )
    if result.route == "not_found":
        raise ToolError(
            "ORDER_OR_ITEM_NOT_FOUND",
            "That order and item do not exist for this customer. Call get_order first and use an "
            "item_id from its result.",
        )
    return result.to_dict()


TOOLS = [
    ToolSpec(
        name="list_customer_orders",
        description="List the current customer's recent orders (number, status, items, delivery date). "
        "Use it when the customer has not said which order they mean.",
        input_model=NoInput,
        handler=list_customer_orders,
    ),
    ToolSpec(
        name="get_order",
        description="Get one order that belongs to the current customer: status, dates, "
        "days_since_delivery, items with item_id, price paid, and final-sale flag. Returns "
        "ORDER_NOT_FOUND if the order is not this customer's.",
        input_model=OrderInput,
        handler=get_order,
    ),
    ToolSpec(
        name="check_return_eligibility",
        description="Decide whether one item can be returned or refunded. This applies the store's "
        "rules (delivery date, 30-day return window, final sale, damage and warranty windows) and is "
        "the only source of truth for eligibility: never work it out yourself. Call get_order first "
        "to get the item_id. Returns route (self_service_return, staff_review, or not_eligible), "
        "rule_code, days_since_delivery, window_days, and refund_amount.",
        input_model=EligibilityInput,
        handler=check_return_eligibility,
    ),
]
