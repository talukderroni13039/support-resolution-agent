"""Shipment tool: tracking status from the mock carrier."""

from __future__ import annotations

from src.domains.agent.runner import RunContext
from src.domains.agent.tool_registry import ToolError, ToolSpec
from src.domains.agent.tools.order import ORDER_NOT_FOUND_HINT, OrderInput
from src.domains.orders.services import shipment_service


def get_shipment_status(ctx: RunContext, args: OrderInput) -> dict:
    try:
        status = shipment_service.get_shipment_status(ctx.db, ctx.customer_id, args.order_number)
    except shipment_service.ShipmentNotFound as exc:
        raise ToolError(
            "NO_SHIPMENT_YET",
            f"This order has no shipment: its status is '{exc}'. Tell the customer the order status instead.",
        ) from exc
    if status is None:
        raise ToolError("ORDER_NOT_FOUND", ORDER_NOT_FOUND_HINT)
    return status


TOOLS = [
    ToolSpec(
        name="get_shipment_status",
        description="Get tracking for one of the current customer's orders: carrier, tracking number, "
        "shipment status (label_created, in_transit, out_for_delivery, delivered, lost), and the "
        "estimated delivery date. Use it for 'where is my order' questions.",
        input_model=OrderInput,
        handler=get_shipment_status,
    ),
]
