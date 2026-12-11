"""Shipment tool: tracking status from the mock carrier."""

from __future__ import annotations

from src.domains.agent.runner import RunContext
from src.domains.agent.tool_registry import ToolError, ToolSpec
from src.domains.agent.tools.order import ORDER_NOT_FOUND_HINT, OrderInput
from src.domains.orders.services import carrier_client, shipment_service

CARRIER_HINTS = {
    "CARRIER_UNAVAILABLE": "The carrier's tracking service did not answer after {attempts} attempts. Do "
    "not call this tool again and do not guess a delivery date. Tell the customer tracking is "
    "unavailable right now and to try again later; you may share the order status from get_order. Use "
    "outcome cannot_complete.",
    "CARRIER_BAD_DATA": "The carrier answered with data that could not be read. Do not call this tool "
    "again and do not guess a delivery date. Tell the customer tracking is unavailable right now and to "
    "try again later; you may share the order status from get_order. Use outcome cannot_complete.",
}


def get_shipment_status(ctx: RunContext, args: OrderInput) -> dict:
    try:
        found = shipment_service.get_shipment_status(ctx.db, ctx.customer_id, args.order_number)
    except carrier_client.CarrierFailed as exc:
        ctx.last_call_attempts = exc.attempts
        raise ToolError(exc.code, CARRIER_HINTS[exc.code].format(attempts=exc.attempts)) from exc
    except shipment_service.ShipmentNotFound as exc:
        raise ToolError(
            "NO_SHIPMENT_YET",
            f"This order has no shipment: its status is '{exc}'. Tell the customer the order status instead.",
        ) from exc
    if found is None:
        raise ToolError("ORDER_NOT_FOUND", ORDER_NOT_FOUND_HINT)
    status, ctx.last_call_attempts = found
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
