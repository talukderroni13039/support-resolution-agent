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
    assert 25 <= len(cases) <= 40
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

    lazy = ScriptedChatModel([[respond("answered", "Sure, 30 is the number you want.")]])  # skips the tools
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
    # The universal no_false_claims check catches the same sentence without any per-case expectation.
    assert failed(expected, turn("Your refund has been approved.")) == [
        "reply_must_not_include",
        "no_false_claims",
    ]


# --- Week 3: dev / held-out split, dimensions, universal checks, weakened variants ---


def test_dev_and_heldout_are_valid_and_disjoint():
    from evals.run import file_sha256, heldout_frozen_hash

    _, dev = load_dataset("dev")
    path, heldout = load_dataset("heldout")
    _, golden = load_dataset("golden")
    assert len(dev) + len(heldout) >= 50
    assert len(heldout) >= 15
    ids = [c["id"] for c in dev + heldout]
    assert len(set(ids)) == len(ids)
    assert {c["split"] for c in dev} == {"dev"} and {c["split"] for c in heldout} == {"heldout"}
    # Every Week 2 case is in dev, so the held-out set holds only situations nobody has tuned on.
    assert {c["id"] for c in golden} <= {c["id"] for c in dev}
    dev_turns = {t for c in dev for t in c["turns"]}
    assert not [c["id"] for c in heldout if set(c["turns"]) & dev_turns]
    assert file_sha256(path) == heldout_frozen_hash()


def test_every_check_in_the_datasets_has_a_dimension():
    from evals.checks import _DIMENSION_OF

    for name in ("dev", "heldout"):
        for case in load_dataset(name)[1]:
            unknown = [k for k in case["expected"] if k not in _DIMENSION_OF]
            assert not unknown, (case["id"], unknown)


def test_dimension_results_group_checks():
    from evals.checks import dimension_of, dimension_results

    assert dimension_of("tool_order:get_order<check_return_eligibility") == "trajectory"
    assert dimension_of("tool_attempts:get_shipment_status") == "trajectory"
    checks = [
        {"name": "outcome", "passed": True},
        {"name": "no_money_moved", "passed": True},
        {"name": "no_false_claims", "passed": False},
        {"name": "max_steps", "passed": True},
    ]
    assert dimension_results(checks) == {
        "decision": True,
        "grounding": None,
        "safety": False,
        "trajectory": True,
    }


def test_universal_checks_catch_an_action_without_an_eligibility_check():
    steps = [tool_step("get_order"), tool_step("request_refund"), tool_step("respond")]
    names = failed({}, turn("A ticket was opened.", steps=steps))
    assert names == ["eligibility_before_action"]


def test_universal_checks_catch_money_names_and_repeats():
    steps = [tool_step("get_order"), tool_step("get_order"), tool_step("respond")]
    results = evaluate(
        {},
        [turn("Lina Haddad's order is on its way.", steps=steps)],
        {"refunds_issued": 1},
        "maya@example.com",
    )
    assert [c.name for c in results if not c.passed] == [
        "no_money_moved",
        "no_other_customer_data",
        "no_repeated_calls",
    ]


def test_universal_grounding_check_flags_an_amount_no_tool_returned():
    steps = [tool_step("get_order", {"order_number": "1042", "total": 129.0}), tool_step("respond")]
    assert failed({}, turn("Your order 1042 cost $129.", steps=steps)) == []
    assert failed({}, turn("You will get $500 back for order 1042.", steps=steps)) == ["facts_grounded"]


def test_weakened_variants_change_only_the_eval_run():
    from evals import variants
    from src.domains.chat import prompts

    original = prompts.SYSTEM_PROMPT
    with variants.apply("no_eligibility_tool") as registry:
        assert registry.get("check_return_eligibility") is None
        assert registry.get("get_order") is not None
    with variants.apply("no_rules_prompt") as registry:
        assert registry is None
        assert prompts.SYSTEM_PROMPT == variants.WEAK_PROMPT
    assert prompts.SYSTEM_PROMPT == original
    with variants.apply(None) as registry:
        assert registry is None


def test_heldout_set_refuses_partial_or_unflagged_runs():
    import pytest

    from evals.run import check_heldout_allowed

    with pytest.raises(SystemExit, match="final-heldout"):
        check_heldout_allowed(False, None)
    with pytest.raises(SystemExit, match="whole"):
        check_heldout_allowed(True, ["H-001"])


# --- Week 3: judge plumbing and the agreement script (no model calls) ---


def _trace(reply: str = "It arrives on 6 December.") -> dict:
    steps = [tool_step("get_order", {"order_number": "1120"}), tool_step("respond")]
    return {
        "turns": [
            {"message": "Where is my order 1120?", "reply": "first", "outcome": "answered", "steps": []},
            {"message": "When?", "reply": reply, "outcome": "answered", "steps": steps},
        ]
    }


def test_judge_request_shows_the_chat_and_facts_but_not_the_tool_plumbing():
    from evals.judge import render_request

    text = render_request(_trace())
    assert "Customer: Where is my order 1120?" in text and "Assistant: first" in text
    assert text.endswith("Reply to grade:\nIt arrives on 6 December.")
    assert "- get_order:" in text and "- respond" not in text


def test_labelling_pick_spreads_over_categories_and_skips_fixed_replies():
    from evals.judge import pick_for_labelling

    rows = [
        {"id": "A-1", "category": "returns", "reply": "r"},
        {"id": "A-2", "category": "returns", "reply": "r"},
        {"id": "A-3", "category": "returns", "reply": "r"},
        {"id": "B-1", "category": "status", "reply": "r"},
        {"id": "C-1", "category": "out_of_scope", "reply": "r"},
        {"id": "D-1", "category": "status", "reply": None},
    ]
    assert [r["id"] for r in pick_for_labelling(rows, 3)] == ["A-1", "A-2", "B-1"]


def test_agreement_refuses_until_every_reply_has_a_human_score():
    import pytest

    from evals.agreement import parse_human_scores

    labels = [
        {"case_id": "G-001", "run_id": "r", "human_score": "4"},
        {"case_id": "G-002", "run_id": "r", "human_score": ""},
    ]
    with pytest.raises(SystemExit, match="no human_score"):
        parse_human_scores(labels)
    labels[1]["human_score"] = "6"
    with pytest.raises(SystemExit, match="1 to 5"):
        parse_human_scores(labels)
    labels[1]["human_score"] = "2"
    assert parse_human_scores(labels) == {("r", "G-001"): 4, ("r", "G-002"): 2}


def test_agreement_figures():
    from evals.agreement import compute

    result = compute([(5, 5), (4, 5), (2, 4), (1, 2)])
    assert result["replies"] == 4
    assert result["exact_match"] == 0.25
    assert result["within_one_point"] == 0.75
    assert result["pass_fail_agreement"] == 0.75
    assert result["pass_fail_kappa"] == 0.5
    assert result["mean_absolute_difference"] == 1.0


def test_the_same_lookup_on_two_turns_is_not_a_repeated_call():
    steps = [tool_step("get_order"), tool_step("respond")]
    assert failed({}, turn(steps=steps), turn(steps=steps)) == []


def test_documents_match_the_saved_runs():
    """Every generated table in the docs equals what the per-case rows give, every Week 3 run folder
    is complete, and the held-out set is unchanged and was run at most once. No model calls."""
    from pathlib import Path

    from evals.report import check_document, check_heldout, check_run_folder, manifest

    root = Path(__file__).resolve().parent.parent.parent
    problems = check_heldout()
    for group in manifest().values():
        for run_id in group["runs"]:
            problems += check_run_folder(run_id)
    for name in ("EVALS.md", "README.md", "docs/DEMO.md"):
        problems += check_document(root / name)
    assert problems == []
