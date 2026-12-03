"""Return and refund eligibility (spec section 4).

Pure functions over order facts and a date: no database, no clock, no model. The model reads the
result and explains it; it never decides it.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Literal

Condition = Literal["unworn", "worn", "defective", "damaged_on_arrival"]
CONDITIONS: tuple[str, ...] = ("unworn", "worn", "defective", "damaged_on_arrival")

Route = Literal["not_found", "not_eligible", "staff_review", "self_service_return"]


@dataclass(frozen=True)
class EligibilityLimits:
    return_window_days: int = 30
    damage_report_days: int = 7
    warranty_days: int = 180


@dataclass(frozen=True)
class OrderFacts:
    belongs_to_customer: bool
    status: str = "delivered"
    delivered_at: datetime | None = None


@dataclass(frozen=True)
class ItemFacts:
    unit_price: Decimal
    quantity: int = 1
    is_final_sale: bool = False
    return_status: str = "none"


@dataclass(frozen=True)
class EligibilityResult:
    route: Route
    rule_code: str
    days_since_delivery: int | None = None
    window_days: int | None = None
    refund_amount: float | None = None

    def to_dict(self) -> dict:
        return asdict(self)


def days_since(delivered_at: datetime | None, today: date) -> int | None:
    return (today - delivered_at.date()).days if delivered_at else None


def check_eligibility(
    order: OrderFacts | None,
    item: ItemFacts | None,
    condition: Condition,
    today: date,
    limits: EligibilityLimits = EligibilityLimits(),
) -> EligibilityResult:
    """Apply the rules in order; the first match wins."""
    # 1. Order (or item) does not belong to this customer.
    if order is None or not order.belongs_to_customer or item is None:
        return EligibilityResult("not_found", "NOT_FOUND")

    # 2. Not delivered: processing, shipped, cancelled.
    if order.status != "delivered" or order.delivered_at is None:
        return EligibilityResult("not_eligible", "NOT_DELIVERED")

    days = days_since(order.delivered_at, today)
    price_paid = float(item.unit_price * item.quantity)

    # 3. Already returned or refunded.
    if item.return_status != "none":
        return EligibilityResult("not_eligible", "ALREADY_RETURNED", days)

    # 4. Damaged on arrival, reported in time: staff decide, full refund proposed.
    if condition == "damaged_on_arrival" and days <= limits.damage_report_days:
        return EligibilityResult(
            "staff_review", "DAMAGED_ON_ARRIVAL", days, limits.damage_report_days, price_paid
        )

    # 5. Defective inside the warranty: staff decide.
    if condition == "defective" and days <= limits.warranty_days:
        return EligibilityResult("staff_review", "WARRANTY_CLAIM", days, limits.warranty_days)

    # 6. Final sale (and neither damaged nor defective).
    if item.is_final_sale and condition in ("unworn", "worn"):
        return EligibilityResult("not_eligible", "FINAL_SALE", days)

    # 7. Worn.
    if condition == "worn":
        return EligibilityResult("not_eligible", "WORN", days, limits.return_window_days)

    # 8. Unworn inside the return window.
    if condition == "unworn" and days <= limits.return_window_days:
        return EligibilityResult(
            "self_service_return", "WITHIN_WINDOW", days, limits.return_window_days, price_paid
        )

    # 9. Otherwise the relevant window has passed.
    window = {
        "damaged_on_arrival": limits.damage_report_days,
        "defective": limits.warranty_days,
    }.get(condition, limits.return_window_days)
    return EligibilityResult("not_eligible", "WINDOW_EXPIRED", days, window)
