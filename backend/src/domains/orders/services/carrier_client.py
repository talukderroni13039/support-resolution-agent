"""The mock carrier: the one "outside system" the agent reads from.

It answers from the seeded shipment row, but it is treated like a real HTTP service: every answer is
validated against a schema, transient failures are retried with backoff, and faults can be injected
(`FAULTS=carrier:timeout`). The carrier runs in-process, so a timeout here is simulated by the fault
plan rather than measured with a clock.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, ValidationError

from src.core.retry import DEFAULT_RETRIES, TransientError, retry_call
from src.domains.orders.models import Shipment
from src.llm import fault_injection


class CarrierTimeout(TransientError):
    pass


class CarrierUnavailable(TransientError):
    pass


class CarrierFailed(Exception):
    """The carrier could not be used for this lookup, after retries where they apply."""

    def __init__(self, code: str, attempts: int) -> None:
        super().__init__(code)
        self.code = code
        self.attempts = attempts


class TrackingInfo(BaseModel):
    carrier: str
    tracking_number: str
    status: Literal["label_created", "in_transit", "out_for_delivery", "delivered", "lost"]
    estimated_delivery: date | None
    last_update_at: datetime


def _call_carrier(shipment: Shipment) -> dict:
    """One request to the carrier. Raises a transient error or returns its raw answer."""
    fault = fault_injection.current().take("carrier")
    if fault == "timeout":
        raise CarrierTimeout("carrier did not answer in time")
    if fault in ("down", "error"):
        raise CarrierUnavailable("carrier refused the request")
    if fault == "empty":
        return {}
    if fault == "malformed":
        return {"carrier": shipment.carrier, "status": 42, "eta": "soon"}
    return {
        "carrier": shipment.carrier,
        "tracking_number": shipment.tracking_number,
        "status": shipment.status,
        "estimated_delivery": shipment.estimated_delivery,
        "last_update_at": shipment.last_update_at,
    }


def track(shipment: Shipment, retries: int = DEFAULT_RETRIES) -> tuple[TrackingInfo, int]:
    """Tracking for one shipment and the number of attempts it took."""
    attempts = 1

    def count(attempt: int, _: BaseException) -> None:
        nonlocal attempts
        attempts = attempt + 1

    try:
        raw = retry_call(lambda: _call_carrier(shipment), retries=retries, on_retry=count)
    except TransientError as exc:
        raise CarrierFailed("CARRIER_UNAVAILABLE", attempts) from exc
    try:
        return TrackingInfo.model_validate(raw), attempts
    except ValidationError as exc:
        raise CarrierFailed("CARRIER_BAD_DATA", attempts) from exc
