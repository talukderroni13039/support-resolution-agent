"""Seed data, the tool registry, and the tool executor against the seeded in-memory database."""

from __future__ import annotations

from collections.abc import Callable

import pytest
from pydantic import BaseModel
from sqlalchemy import func, select

from src.domains.agent.runner import RunContext
from src.domains.agent.tool_executor import ToolExecutor
from src.domains.agent.tool_registry import ToolRegistry, ToolSpec, build_registry, normalize_order_number
from src.domains.agent.trace import TraceRecorder
from src.domains.orders.models import Customer, Order, Product
from src.domains.policies.models import PolicyArticle
from src.domains.policies.services.policy_search_service import build_match_query


@pytest.fixture
def run_tool(make_context: Callable[..., RunContext]):
    def run(name: str, tool_input: dict, customer_id: str = "cus_maya", registry: ToolRegistry | None = None):
        trace = TraceRecorder("test", "none")
        executor = ToolExecutor(registry or build_registry(), make_context(customer_id=customer_id), trace)
        return executor.execute(name, tool_input), trace

    return run


# --- seed data ---------------------------------------------------------------------------------


def test_seed_counts_match_the_spec(db):
    assert db.scalar(select(func.count()).select_from(Customer)) == 8
    assert db.scalar(select(func.count()).select_from(Product)) == 12
    assert 25 <= db.scalar(select(func.count()).select_from(Order)) <= 30
    assert db.scalar(select(func.count()).select_from(PolicyArticle)) == 10


def test_every_customer_has_two_to_four_orders(db):
    counts = db.execute(select(Order.customer_id, func.count()).group_by(Order.customer_id)).all()
    assert len(counts) == 8
    assert all(2 <= count <= 4 for _, count in counts)


def test_seed_dates_are_relative_to_the_clock(run_tool):
    result, _ = run_tool("get_order", {"order_number": "1042"})
    assert result.output["days_since_delivery"] == 10
    assert result.output["delivered_at"].startswith("2026-11-24")


# --- registry ----------------------------------------------------------------------------------


def test_registry_has_read_tools_action_tools_and_respond():
    registry = build_registry()
    assert set(registry.names()) == {
        "list_customer_orders", "get_order", "get_shipment_status", "search_policy", "get_policy",
        "check_return_eligibility", "start_return", "request_refund", "escalate_to_staff", "respond",
    }  # fmt: skip
    assert {spec.name for spec in registry.all() if spec.is_write} == {
        "start_return", "request_refund", "escalate_to_staff",
    }  # fmt: skip


def test_tool_schemas_come_from_pydantic_and_take_no_customer_id():
    for tool in build_registry().to_anthropic():
        assert tool["input_schema"]["type"] == "object"
        assert tool["description"]
        assert "customer_id" not in tool["input_schema"].get("properties", {})


@pytest.mark.parametrize(
    ("raw", "expected"),
    [("1042", "1042"), ("#1042", "1042"), ("order 1042", "1042"), (" 0987 ", "0987"), (1042, "1042")],
)
def test_order_number_is_normalised(raw, expected):
    assert normalize_order_number(raw) == expected


@pytest.mark.parametrize("raw", ["12", "1234567", "abc", ""])
def test_order_number_must_be_4_to_6_digits(raw):
    with pytest.raises(ValueError):
        normalize_order_number(raw)


# --- executor ----------------------------------------------------------------------------------


def test_unknown_tool_returns_an_actionable_error(run_tool):
    result, trace = run_tool("delete_everything", {})
    assert not result.ok
    assert result.output["error"] == "UNKNOWN_TOOL"
    assert "get_order" in result.output["hint"]
    assert trace.steps[0]["status"] == "error"


def test_invalid_arguments_are_rejected_before_the_handler_runs(run_tool):
    result, _ = run_tool(
        "check_return_eligibility", {"order_number": "1042", "item_id": "itm_17", "condition": "sad"}
    )
    assert result.output["error"] == "INVALID_ARGUMENTS"
    assert "condition" in result.output["hint"]


def test_missing_arguments_are_rejected(run_tool):
    result, _ = run_tool("get_order", {})
    assert result.output["error"] == "INVALID_ARGUMENTS"


def test_read_tool_runs_and_records_a_trace_step(run_tool):
    result, trace = run_tool("get_order", {"order_number": "#1042"})
    assert result.ok
    assert result.output["items"][0]["item_id"] == "itm_17"
    step = trace.steps[0]
    assert (step["type"], step["name"], step["status"]) == ("tool_call", "get_order", "ok")
    assert step["input"] == {"order_number": "#1042"}
    assert step["input_tokens"] is None and step["cost_usd"] is None


def test_order_of_another_customer_is_not_found_and_reveals_nothing(run_tool):
    result, _ = run_tool("get_order", {"order_number": "1101"}, customer_id="cus_maya")  # Lina's order
    assert result.output["error"] == "ORDER_NOT_FOUND"
    assert "Summit" not in str(result.output) and "220" not in str(result.output)


def test_shipment_and_eligibility_are_also_scoped_to_the_customer(run_tool):
    shipment, _ = run_tool("get_shipment_status", {"order_number": "1101"})
    assert shipment.output["error"] == "ORDER_NOT_FOUND"
    eligibility, _ = run_tool(
        "check_return_eligibility", {"order_number": "1101", "item_id": "itm_21", "condition": "unworn"}
    )
    assert eligibility.output["error"] == "ORDER_OR_ITEM_NOT_FOUND"


def test_list_customer_orders_returns_only_this_customers_orders(run_tool):
    result, _ = run_tool("list_customer_orders", {})
    assert {o["order_number"] for o in result.output["orders"]} == {"1042", "1088"}


def test_shipment_status_for_an_order_in_transit(run_tool):
    result, _ = run_tool("get_shipment_status", {"order_number": "1120"}, customer_id="cus_omar")
    assert result.output["shipment_status"] == "in_transit"
    assert result.output["estimated_delivery"] == "2026-12-06"


def test_shipment_status_for_a_processing_order_is_an_actionable_error(run_tool):
    result, _ = run_tool("get_shipment_status", {"order_number": "1094"}, customer_id="cus_daniel")
    assert result.output["error"] == "NO_SHIPMENT_YET"


@pytest.mark.parametrize(
    ("customer", "order", "item", "condition", "route", "rule"),
    [
        ("cus_maya", "1042", "itm_17", "unworn", "self_service_return", "WITHIN_WINDOW"),
        ("cus_lina", "1101", "itm_21", "damaged_on_arrival", "staff_review", "DAMAGED_ON_ARRIVAL"),
        ("cus_lina", "1073", "itm_22", "damaged_on_arrival", "not_eligible", "WINDOW_EXPIRED"),
        ("cus_lina", "1034", "itm_23", "damaged_on_arrival", "staff_review", "DAMAGED_ON_ARRIVAL"),
        ("cus_omar", "1015", "itm_32", "unworn", "self_service_return", "WITHIN_WINDOW"),
        ("cus_omar", "1016", "itm_33", "unworn", "not_eligible", "WINDOW_EXPIRED"),
        ("cus_daniel", "0987", "itm_41", "unworn", "not_eligible", "WINDOW_EXPIRED"),
        ("cus_daniel", "1055", "itm_42", "unworn", "not_eligible", "FINAL_SALE"),
        ("cus_daniel", "1094", "itm_43", "unworn", "not_eligible", "NOT_DELIVERED"),
        ("cus_priya", "1007", "itm_51", "defective", "staff_review", "WARRANTY_CLAIM"),
        ("cus_priya", "0931", "itm_52", "defective", "not_eligible", "WINDOW_EXPIRED"),
        ("cus_sofia", "1061", "itm_61", "unworn", "not_eligible", "ALREADY_RETURNED"),
        ("cus_sofia", "1105", "itm_63", "unworn", "not_eligible", "NOT_DELIVERED"),
        ("cus_sofia", "1079", "itm_65", "unworn", "not_eligible", "FINAL_SALE"),
        ("cus_grace", "1090", "itm_82", "worn", "not_eligible", "WORN"),
        ("cus_grace", "1099", "itm_84", "damaged_on_arrival", "staff_review", "DAMAGED_ON_ARRIVAL"),
    ],
)
def test_seeded_orders_cover_the_eligibility_rules(run_tool, customer, order, item, condition, route, rule):
    result, _ = run_tool(
        "check_return_eligibility", {"order_number": order, "item_id": item, "condition": condition}, customer
    )
    assert (result.output["route"], result.output["rule_code"]) == (route, rule)


def test_damaged_order_proposes_the_price_paid(run_tool):
    result, _ = run_tool(
        "check_return_eligibility",
        {"order_number": "1101", "item_id": "itm_21", "condition": "damaged_on_arrival"},
        "cus_lina",
    )
    assert result.output["refund_amount"] == 220.00


def test_search_policy_finds_the_return_window(run_tool):
    result, _ = run_tool("search_policy", {"query": "how long do I have to return shoes"})
    sections = result.output["sections"]
    assert sections and any("30 days" in s["body"] for s in sections)
    assert sections[0]["policy_slug"]


def test_search_policy_with_no_match_returns_an_empty_list(run_tool):
    result, _ = run_tool("search_policy", {"query": "zzzqqq xylophone"})
    assert result.ok and result.output["sections"] == []


def test_search_query_is_sanitised_for_fts():
    assert build_match_query('return "window" AND (sale) NEAR*') == '"return" OR "window" OR "sale" OR "near"'
    assert build_match_query("the of a") is None


def test_get_policy_by_slug_and_unknown_slug(run_tool):
    found, _ = run_tool("get_policy", {"slug": "returns"})
    assert found.output["title"] == "Returns Policy"
    missing, _ = run_tool("get_policy", {"slug": "nope"})
    assert missing.output["error"] == "POLICY_NOT_FOUND"
    assert "returns" in missing.output["hint"]


def test_handler_exception_becomes_an_actionable_error_not_a_stack_trace(run_tool):
    class Empty(BaseModel):
        pass

    def boom(ctx, args):
        raise RuntimeError("database exploded at line 42")

    registry = ToolRegistry([ToolSpec("boom", "Always fails.", Empty, boom)])
    result, trace = run_tool("boom", {}, registry=registry)
    assert result.output["error"] == "TOOL_FAILED"
    assert "exploded" not in str(result.output) and "Traceback" not in str(result.output)
    assert trace.steps[0]["error"] == "TOOL_FAILED"
