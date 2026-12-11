"""Shipment status for one order. Tracking comes from the mock carrier (`carrier_client`), which
validates the answer, retries transient failures, and can be made to fail with `FAULTS`."""

from __future__ import annotations

from sqlalchemy.orm import Session

from src.core.clock import iso_utc
from src.domains.orders import repositories
from src.domains.orders.services import carrier_client


class ShipmentNotFound(Exception):
    pass


def get_shipment_status(db: Session, customer_id: str, order_number: str) -> tuple[dict, int] | None:
    """Tracking facts and the number of carrier attempts, or None when the order is not this
    customer's. Raises `carrier_client.CarrierFailed` when the carrier cannot be used."""
    order = repositories.get_order_for_customer(db, customer_id, order_number)
    if order is None:
        return None
    shipment = order.shipment
    if shipment is None:
        raise ShipmentNotFound(order.status)
    tracking, attempts = carrier_client.track(shipment)
    return {
        "order_number": order.order_number,
        "order_status": order.status,
        "carrier": tracking.carrier,
        "tracking_number": tracking.tracking_number,
        "shipment_status": tracking.status,
        "estimated_delivery": tracking.estimated_delivery.isoformat()
        if tracking.estimated_delivery
        else None,
        "delivered_at": iso_utc(order.delivered_at),
        "last_update_at": iso_utc(tracking.last_update_at),
    }, attempts
