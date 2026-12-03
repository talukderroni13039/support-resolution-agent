"""Mock carrier. Reads the seeded shipment row; Week 2 wraps this with timeouts, retries, and faults."""

from __future__ import annotations

from sqlalchemy.orm import Session

from src.core.clock import iso_utc
from src.domains.orders import repositories


class ShipmentNotFound(Exception):
    pass


def get_shipment_status(db: Session, customer_id: str, order_number: str) -> dict | None:
    """Return tracking facts, or None when the order is not this customer's."""
    order = repositories.get_order_for_customer(db, customer_id, order_number)
    if order is None:
        return None
    shipment = order.shipment
    if shipment is None:
        raise ShipmentNotFound(order.status)
    return {
        "order_number": order.order_number,
        "order_status": order.status,
        "carrier": shipment.carrier,
        "tracking_number": shipment.tracking_number,
        "shipment_status": shipment.status,
        "estimated_delivery": shipment.estimated_delivery.isoformat()
        if shipment.estimated_delivery
        else None,
        "delivered_at": iso_utc(order.delivered_at),
        "last_update_at": iso_utc(shipment.last_update_at),
    }
