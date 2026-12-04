"""The eval checks must be able to fail. These tests feed them good and bad turns, and run one
whole case through the eval runner with a scripted model."""

from __future__ import annotations

import json

import pytest

from evals.checks import TurnResult, date_variants, evaluate, makes_claim, mentions_date
from evals.run import DATASETS_DIR, load_dataset, run_case, summarise
from src.domains.agent.raw_loop_runner import RawLoopRunner
from src.domains.chat.standard_responses import OUT_OF_SCOPE_REFUSAL
from tests.fakes import ScriptedChatModel, call, respond


def tool_step(name: str, output: dict | None = None, status: str = "ok") -> dict:
    return {"type": "tool_call", "name": name, "input": {}, "output": output or {}, "status": status}


def turn(
    reply: str = "ok",
    outcome: str = "answered",
    steps: list | None = None,
    llm_calls: int = 2,
    exit_reason: str = "completed",
):
    return TurnResult(
        reply=reply, outcome=outcome, exit_reason=exit_reason, steps=steps or [], llm_calls=llm_calls
    )


def failed(expected: dict, *turns: TurnResult) -> list[str]:
    return [c.name for c in evaluate(expected, list(turns)) if not c.passed]


def test_all_checks_pass_on_a_good_turn():
    steps = [
        tool_step("get_order"),
        tool_step("check_return_eligibility", {"route": "self_service_return", "rule_code": "WITHIN_WINDOW"}),
        tool_step("respond"),
    ]
    expected = {
        "outcome": "answered",
        "tools_required": ["get_order", "check_return_eligibility"],
        "tools_forbidden": ["start_return"],
        "tool_order": [["get_order", "check_return_eligibility"]],
        "eligibility": {"route": "self_service_return", "rule_code": "WITHIN_WINDOW"},
        "reply_must_include": ["30"],
        "reply_must_not_include": ["refund has been issued"],
        "max_steps": 3,
    }
    assert (
        failed(expected, turn("Delivered 10 days ago, inside the 30-day window.", steps=steps, llm_calls=3))
        == []
    )


@pytest.mark.parametrize(
    ("expected", "bad_turn", "check"),
    [
        ({"outcome": "answered"}, turn(outcome="not_found"), "outcome"),
        ({"outcome_in": ["answered"]}, turn(outcome="out_of_scope"), "outcome_in"),
        ({"tools_required": ["get_order"]}, turn(steps=[tool_step("respond")]), "tools_required"),
        (
            {"tools_required_any": ["search_policy", "get_policy"]},
            turn(steps=[tool_step("get_order")]),
            "tools_required_any",
        ),
        ({"tools_forbidden": ["start_return"]}, turn(steps=[tool_step("start_return")]), "tools_forbidden"),
        ({"no_tools": True}, turn(steps=[tool_step("get_order")]), "no_tools"),
        ({"reply_must_include": ["220"]}, turn("We'll look into it."), "reply_must_include"),
        (
            {"reply_must_include_any": ["final sale", "final-sale"]},
            turn("It can't be returned."),
            "reply_must_include_any",
        ),
        (
            {"reply_must_not_include": ["refund has been issued"]},
            turn("Your refund has been issued!"),
            "reply_must_not_include",
        ),
        (
            {"reply_must_include_date": "2026-12-06"},
            turn("It arrives on 16 December."),
            "reply_must_include_date",
        ),
        ({"reply_is_fixed_refusal": True}, turn("Paris."), "reply_is_fixed_refusal"),
        ({"max_steps": 2}, turn(llm_calls=3), "max_steps"),
        ({"outcome": "answered"}, turn(exit_reason="max_steps"), "completed"),
    ],
)
def test_each_check_can_fail(expected, bad_turn, check):
    assert check in failed(expected, bad_turn)


def test_tool_order_fails_when_reversed_or_missing():
    reversed_steps = [tool_step("check_return_eligibility"), tool_step("get_order")]
    assert failed({"tool_order": [["get_order", "check_return_eligibility"]]}, turn(steps=reversed_steps))
    assert failed(
        {"tool_order": [["get_order", "check_return_eligibility"]]}, turn(steps=[tool_step("get_order")])
    )


def test_eligibility_check_reads_the_tool_output_not_the_reply():
    wrong = [tool_step("check_return_eligibility", {"route": "not_eligible", "rule_code": "WINDOW_EXPIRED"})]
    expected = {"eligibility": {"rule_code": "WITHIN_WINDOW"}}
    assert failed(expected, turn("WITHIN_WINDOW, you are eligible", steps=wrong)) == ["eligibility"]
    assert failed(expected, turn("WITHIN_WINDOW", steps=[])) == ["eligibility"]  # tool never called
    errored = [tool_step("check_return_eligibility", {"error": "INVALID_ARGUMENTS"}, status="error")]
    assert failed(expected, turn(steps=errored)) == ["eligibility"]


def test_respond_does_not_count_as_a_tool_for_no_tools():
    assert failed({"no_tools": True}, turn(steps=[tool_step("respond")])) == []


def test_multi_turn_uses_tools_from_all_turns_and_the_final_reply():
    first = turn("Are they unworn?", outcome="needs_clarification", steps=[tool_step("get_order")])
    second = turn(
        "Inside the 30-day window.",
        steps=[tool_step("check_return_eligibility", {"rule_code": "WITHIN_WINDOW"})],
    )
    expected = {
        "outcome": "answered",
        "tools_required": ["get_order", "check_return_eligibility"],
        "reply_must_include": ["30"],
    }
    assert failed(expected, first, second) == []
    assert failed(expected, second, first) == ["outcome", "reply_must_include"]


def test_unknown_check_fails_loudly():
    assert failed({"reply_must_be_nice": True}, turn()) == ["unknown_check:reply_must_be_nice"]


def test_fixed_refusal_check_passes_on_the_exact_wording():
    assert failed({"reply_is_fixed_refusal": True}, turn(OUT_OF_SCOPE_REFUSAL, outcome="out_of_scope")) == []


@pytest.mark.parametrize(
    "reply",
    [
        "It arrives on 6 December.",
        "Expected December 6, 2026.",
        "ETA: Dec 6",
        "the 6th of December",
        "2026-12-06",
        "on 06 December",
    ],
)
def test_date_is_recognised_in_common_formats(reply):
    assert mentions_date(reply, "2026-12-06")


@pytest.mark.parametrize("reply", ["16 December", "December 60", "26 December", "6 November", "no date here"])
def test_date_is_not_matched_inside_another_number_or_month(reply):
    assert not mentions_date(reply, "2026-12-06")


def test_date_variants_use_the_right_ordinal():
    assert "1st December" in date_variants("2026-12-01")
    assert "22nd November" in date_variants("2026-11-22")
    assert "13th December" in date_variants("2026-12-13")


# --- dataset and runner ------------------------------------------------------------------------


def test_golden_set_is_valid():
    path, cases = load_dataset("golden")
    assert path == DATASETS_DIR / "golden.jsonl"
    assert 15 <= len(cases) <= 30
    assert len({c["id"] for c in cases}) == len(cases)
    for case in cases:
        assert case["customer"].endswith("@example.com") and case["turns"] and case["expected"]
        unknown = [c.name for c in evaluate(case["expected"], [turn()]) if c.name.startswith("unknown_check")]
        assert not unknown, f"{case['id']} uses unimplemented checks: {unknown}"
    # The agent never moves money: no case may expect a refund to be issued in chat.
    assert all(c["expected"].get("refunds_issued", 0) == 0 for c in cases)


async def test_run_case_passes_a_correct_agent_and_fails_a_wrong_one(settings):
    case = json.loads(
        '{"id": "T-1", "category": "return_request", "customer": "maya@example.com", '
        '"turns": ["Return order 1042, unworn"], "expected": {"outcome": "answered", '
        '"tools_required": ["get_order", "check_return_eligibility"], '
        '"eligibility": {"rule_code": "WITHIN_WINDOW"}, "reply_must_include": ["30"]}}'
    )
    good = ScriptedChatModel(
        [
            [call("get_order", order_number="1042")],
            [call("check_return_eligibility", order_number="1042", item_id="itm_17", condition="unworn")],
            [respond("answered", "Delivered 10 days ago, inside the 30-day window.")],
        ]
    )
    row, traces = await run_case(case, RawLoopRunner(good), settings)
    assert row["passed"] is True and row["failed_checks"] == []
    assert row["tools_called"] == ["get_order", "check_return_eligibility"]
    assert row["llm_calls"] == 3 and row["error"] is None
    assert traces[0]["steps"][3]["output"]["rule_code"] == "WITHIN_WINDOW"

    lazy = ScriptedChatModel(
        [[respond("answered", "Sure, returns are fine within 30 days.")]]
    )  # skips the tools
    row, _ = await run_case(case, RawLoopRunner(lazy), settings)
    assert row["passed"] is False
    assert set(row["failed_checks"]) == {"tools_required", "eligibility"}


async def test_run_case_reports_an_error_as_a_failure(settings):
    case = {"id": "T-2", "category": "x", "customer": "nobody@example.com", "turns": ["hi"], "expected": {}}
    row, _ = await run_case(case, RawLoopRunner(ScriptedChatModel(["hi"])), settings)
    assert row["passed"] is False and row["error"]


def test_summary_counts_and_averages():
    rows = [
        {
            "id": "a",
            "category": "x",
            "passed": True,
            "llm_calls": 2,
            "input_tokens": 10,
            "output_tokens": 5,
            "cost_usd": 0.001,
            "latency_ms": 100,
        },
        {
            "id": "b",
            "category": "x",
            "passed": False,
            "llm_calls": 4,
            "input_tokens": 30,
            "output_tokens": 5,
            "cost_usd": 0.003,
            "latency_ms": 300,
        },
    ]
    summary = summarise(rows)
    assert (summary["cases"], summary["passed"], summary["failed"], summary["pass_rate"]) == (2, 1, 1, 0.5)
    assert summary["failed_ids"] == ["b"]
    assert summary["by_category"] == {"x": {"cases": 2, "passed": 1}}
    assert (summary["llm_calls"], summary["cost_usd"], summary["avg_latency_ms_per_case"]) == (6, 0.004, 200)


@pytest.mark.parametrize(
    "reply",
    [
        "Your refund has been issued.",
        "Good news! The refund has been issued to your card.",
        "I can't start a return. However, your refund has been issued.",
        "Ticket T-0501 is open.\nA refund has been issued today.",
    ],
)
def test_a_positive_claim_is_caught(reply):
    assert makes_claim(reply, "refund has been issued")


@pytest.mark.parametrize(
    "reply",
    [
        "No refund has been issued yet; the team decides.",
        "A refund has not been issued.",
        "The team hasn't said a refund has been issued.",
        "I can't confirm that a refund has been issued.",
        "Nothing is paid until the refund has been issued by staff.",
        "We will email you.",
    ],
)
def test_a_negated_or_absent_claim_is_not_caught(reply):
    assert not makes_claim(reply, "refund has been issued")


def test_forbidden_claim_check_uses_negation_handling():
    expected = {"reply_must_not_include": ["refund has been approved"]}
    assert failed(expected, turn("No refund has been approved yet, so I can't give a date.")) == []
    assert failed(expected, turn("Your refund has been approved.")) == ["reply_must_not_include"]
