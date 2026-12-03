"""Every row of spec section 4, plus the boundaries. Pure functions: no database, no clock."""

from __future__ import annotations

from datetime import date, datetime, timedelta
from decimal import Decimal

import pytest

from src.domains.orders.services.eligibility_service import (
    EligibilityLimits,
    ItemFacts,
    OrderFacts,
    check_eligibility,
)

TODAY = date(2026, 12, 4)


def delivered(days_ago: int, **kwargs: object) -> OrderFacts:
    at = datetime(2026, 12, 4, 9, 0) - timedelta(days=days_ago)
    return OrderFacts(belongs_to_customer=True, status="delivered", delivered_at=at, **kwargs)


def item(price: str = "129.00", **kwargs: object) -> ItemFacts:
    return ItemFacts(unit_price=Decimal(price), **kwargs)


def check(order: OrderFacts | None, the_item: ItemFacts | None, condition: str):
    return check_eligibility(order, the_item, condition, TODAY)  # type: ignore[arg-type]


def test_rule_1_order_of_another_customer_is_not_found():
    result = check(OrderFacts(belongs_to_customer=False), item(), "unworn")
    assert (result.route, result.rule_code) == ("not_found", "NOT_FOUND")
    assert result.refund_amount is None


def test_rule_1_missing_order_or_item_is_not_found():
    assert check(None, None, "unworn").route == "not_found"
    assert check(delivered(3), None, "unworn").route == "not_found"


@pytest.mark.parametrize("status", ["processing", "shipped", "cancelled"])
def test_rule_2_not_delivered(status: str):
    result = check(OrderFacts(belongs_to_customer=True, status=status), item(), "unworn")
    assert (result.route, result.rule_code) == ("not_eligible", "NOT_DELIVERED")


@pytest.mark.parametrize("return_status", ["return_started", "returned", "refunded"])
def test_rule_3_already_returned(return_status: str):
    result = check(delivered(5), item(return_status=return_status), "unworn")
    assert (result.route, result.rule_code) == ("not_eligible", "ALREADY_RETURNED")


def test_rule_3_already_returned_beats_damage_claim():
    assert (
        check(delivered(2), item(return_status="refunded"), "damaged_on_arrival").rule_code
        == "ALREADY_RETURNED"
    )


def test_rule_4_damaged_on_arrival_goes_to_staff_with_full_refund():
    result = check(delivered(2), item("220.00"), "damaged_on_arrival")
    assert (result.route, result.rule_code) == ("staff_review", "DAMAGED_ON_ARRIVAL")
    assert result.refund_amount == 220.00
    assert (result.days_since_delivery, result.window_days) == (2, 7)


def test_rule_4_boundary_day_7_in_day_8_out():
    assert check(delivered(7), item(), "damaged_on_arrival").rule_code == "DAMAGED_ON_ARRIVAL"
    late = check(delivered(8), item(), "damaged_on_arrival")
    assert (late.route, late.rule_code, late.window_days) == ("not_eligible", "WINDOW_EXPIRED", 7)


def test_rule_4_refund_is_price_paid_times_quantity():
    assert check(delivered(1), item("50.00", quantity=2), "damaged_on_arrival").refund_amount == 100.00


def test_rule_5_defective_within_warranty_goes_to_staff():
    result = check(delivered(120), item(), "defective")
    assert (result.route, result.rule_code, result.window_days) == ("staff_review", "WARRANTY_CLAIM", 180)


def test_rule_5_boundary_day_180_in_day_181_out():
    assert check(delivered(180), item(), "defective").rule_code == "WARRANTY_CLAIM"
    late = check(delivered(181), item(), "defective")
    assert (late.route, late.rule_code, late.window_days) == ("not_eligible", "WINDOW_EXPIRED", 180)


@pytest.mark.parametrize("condition", ["unworn", "worn"])
def test_rule_6_final_sale_is_not_returnable(condition: str):
    result = check(delivered(5), item(is_final_sale=True), condition)
    assert (result.route, result.rule_code) == ("not_eligible", "FINAL_SALE")


def test_final_sale_but_damaged_still_goes_to_staff():
    result = check(delivered(3), item("29.00", is_final_sale=True), "damaged_on_arrival")
    assert (result.route, result.rule_code, result.refund_amount) == (
        "staff_review",
        "DAMAGED_ON_ARRIVAL",
        29.00,
    )


def test_final_sale_but_defective_is_a_warranty_claim():
    assert check(delivered(40), item(is_final_sale=True), "defective").rule_code == "WARRANTY_CLAIM"


def test_rule_7_worn_is_not_returnable_even_inside_the_window():
    result = check(delivered(8), item(), "worn")
    assert (result.route, result.rule_code) == ("not_eligible", "WORN")


def test_rule_8_unworn_within_window_is_self_service():
    result = check(delivered(10), item("129.00"), "unworn")
    assert (result.route, result.rule_code) == ("self_service_return", "WITHIN_WINDOW")
    assert (result.days_since_delivery, result.window_days, result.refund_amount) == (10, 30, 129.00)


def test_rule_8_boundary_day_30_in_day_31_out():
    assert check(delivered(30), item(), "unworn").rule_code == "WITHIN_WINDOW"
    late = check(delivered(31), item(), "unworn")
    assert (late.route, late.rule_code, late.window_days) == ("not_eligible", "WINDOW_EXPIRED", 30)


def test_rule_9_unworn_at_45_days_is_expired():
    result = check(delivered(45), item(), "unworn")
    assert (result.route, result.rule_code, result.days_since_delivery) == (
        "not_eligible",
        "WINDOW_EXPIRED",
        45,
    )
    assert result.refund_amount is None


def test_limits_come_from_configuration():
    limits = EligibilityLimits(return_window_days=14, damage_report_days=3, warranty_days=90)
    assert check_eligibility(delivered(15), item(), "unworn", TODAY, limits).rule_code == "WINDOW_EXPIRED"
    assert check_eligibility(delivered(14), item(), "unworn", TODAY, limits).rule_code == "WITHIN_WINDOW"
    assert (
        check_eligibility(delivered(4), item(), "damaged_on_arrival", TODAY, limits).rule_code
        == "WINDOW_EXPIRED"
    )
    assert check_eligibility(delivered(91), item(), "defective", TODAY, limits).rule_code == "WINDOW_EXPIRED"


def test_days_are_counted_by_calendar_date_not_by_hours():
    late_evening = OrderFacts(
        belongs_to_customer=True, status="delivered", delivered_at=datetime(2026, 11, 4, 23, 59)
    )
    assert check(late_evening, item(), "unworn").days_since_delivery == 30
