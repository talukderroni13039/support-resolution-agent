"""The harness around the loop: run limits, retries, fault handling, compaction, and output validation.

Every test that drives a loop runs through both runners.
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
from collections.abc import Callable
from datetime import date

import pytest
from pydantic_ai import ModelRequest, ModelResponse, TextPart, ThinkingPart, ToolCallPart, ToolReturnPart
from pydantic_ai.models.function import AgentInfo, FunctionModel

from src.core.retry import TransientError, backoff_delay, retry_call
from src.domains.agent.agent_state import RunGuard, RunStopped
from src.domains.agent.compaction import compact_anthropic_messages, compact_model_messages, should_compact
from src.domains.agent.framework_runner import FrameworkRunner
from src.domains.agent.raw_loop_runner import RawLoopRunner
from src.domains.agent.runner import AgentRun, RunContext
from src.domains.chat.guardrails.output_validator import ValidationInput, validate_reply
from src.domains.chat.standard_responses import FALLBACK_MESSAGE
from src.domains.tickets.models import Refund
from src.llm import fault_injection
from src.llm.budget_guard import LLMError
from src.llm.fault_injection import FaultPlan
from tests.fakes import ScriptedChatModel, call, respond, scripted_function_model

RUNNERS = ["raw", "framework"]


@pytest.fixture(params=RUNNERS)
def run_script(request, make_context: Callable[..., RunContext], settings):
    async def run(script: list, message: str = "hello", overrides: dict | None = None, **kwargs) -> AgentRun:
        context = make_context(message, **kwargs)
        context.settings = dataclasses.replace(settings, **(overrides or {}))
        if request.param == "raw":
            return await RawLoopRunner(ScriptedChatModel(script)).run(context)
        return await FrameworkRunner(context.settings, model=scripted_function_model(script)).run(context)

    run.runner_name = request.param
    return run


def guards(run: AgentRun) -> list[str]:
    return [s["name"] for s in run.steps if s["type"] == "guard"]


def tool_step(run: AgentRun, name: str) -> dict:
    return next(s for s in run.steps if s["type"] == "tool_call" and s["name"] == name)


def assert_stopped(run: AgentRun, exit_reason: str) -> None:
    assert (run.exit_reason, run.status, run.outcome) == (exit_reason, "stopped", None)
    assert run.reply == FALLBACK_MESSAGE
    last = run.steps[-1]
    assert (last["type"], last["name"], last["error"]) == ("guard", "run_stopped", exit_reason)


# --- run limits -----------------------------------------------------------------------------------


async def test_the_same_call_three_times_stops_as_a_loop(run_script):
    run = await run_script([[call("get_order", order_number="1042")]])
    assert_stopped(run, "loop_detected")
    assert [s["name"] for s in run.steps if s["type"] == "tool_call"] == ["get_order", "get_order"]


async def test_three_tool_errors_in_a_row_stop_the_run(run_script):
    script = [[call("get_order", order_number=n)] for n in ("9001", "9002", "9003", "9004")]
    run = await run_script(script)
    assert_stopped(run, "too_many_errors")
    assert sum(1 for s in run.steps if s["type"] == "tool_call" and s["status"] == "error") == 3


async def test_a_success_resets_the_error_count(run_script):
    script = [
        [call("get_order", order_number="9001")],
        [call("get_order", order_number="9002")],
        [call("get_order", order_number="1042")],
        [call("get_order", order_number="9003")],
        [respond("needs_clarification", "Which order do you mean?")],
    ]
    run = await run_script(script)
    assert (run.exit_reason, run.outcome) == ("completed", "needs_clarification")


async def test_cost_cap_stops_before_the_next_model_call(run_script):
    script = [[call("get_order", order_number="1042")], [respond("answered", "Order 1042 is delivered.")]]
    run = await run_script(script, overrides={"run_max_cost_usd": 0.0000001})
    assert_stopped(run, "cost_cap")
    assert run.llm_calls == 1  # the second call was never made


async def test_time_cap_stops_a_slow_run(make_context, settings):
    slow_settings = dataclasses.replace(settings, run_timeout_seconds=0.05)

    class SlowModel(ScriptedChatModel):
        async def complete(self, **request):
            await asyncio.sleep(0.5)
            return await super().complete(**request)

    async def slow_reply(messages: list, info: AgentInfo) -> ModelResponse:
        await asyncio.sleep(0.5)
        return ModelResponse(parts=[TextPart(content="late")])

    for runner in (
        RawLoopRunner(SlowModel([[respond("answered", "late")]])),
        FrameworkRunner(slow_settings, model=FunctionModel(slow_reply, model_name="scripted-model")),
    ):
        context = make_context()
        context.settings = slow_settings
        assert_stopped(await runner.run(context), "timeout")


def test_run_guard_checks_time_with_an_injected_clock(settings):
    now = [0.0]
    guard = RunGuard(dataclasses.replace(settings, run_timeout_seconds=10), now=lambda: now[0])
    guard.before_model_call(0.0)
    now[0] = 10.0
    with pytest.raises(RunStopped) as stopped:
        guard.before_model_call(0.0)
    assert stopped.value.exit_reason == "timeout"


# --- retries --------------------------------------------------------------------------------------


def test_backoff_doubles_and_is_capped():
    assert [backoff_delay(n, base=0.2) for n in (1, 2, 3, 4, 5)] == [0.2, 0.4, 0.8, 1.6, 2.0]


def test_retry_call_retries_transient_errors_only():
    attempts, slept = [], []

    def flaky() -> str:
        attempts.append(1)
        if len(attempts) < 3:
            raise TransientError("try again")
        return "ok"

    assert retry_call(flaky, retries=2, sleep=slept.append) == "ok"
    assert len(attempts) == 3 and len(slept) == 2

    def broken() -> str:
        raise ValueError("a bug, not a blip")

    with pytest.raises(ValueError):
        retry_call(broken, retries=2, sleep=slept.append)
    assert len(slept) == 2  # no retry for a non-transient error


async def test_a_transient_model_error_is_retried_and_the_run_completes(run_script):
    script = [LLMError("LLM_OVERLOADED", "overloaded", retryable=True), [respond("answered", "Hello Maya!")]]
    run = await run_script(script)
    assert (run.exit_reason, run.outcome, run.reply) == ("completed", "answered", "Hello Maya!")
    assert guards(run) == ["model_retry"]
    assert run.llm_calls == 1  # only the call that returned is counted and billed


async def test_a_model_that_stays_down_ends_as_model_error_after_the_retries(run_script):
    run = await run_script([LLMError("LLM_OVERLOADED", "overloaded", retryable=True)])
    assert (run.exit_reason, run.outcome, run.reply) == ("model_error", None, FALLBACK_MESSAGE)
    assert guards(run).count("model_retry") == 2  # LLM_MAX_RETRIES


async def test_a_non_transient_model_error_is_not_retried(run_script):
    run = await run_script([LLMError("LLM_ERROR", "bad request")])
    assert run.exit_reason == "model_error" and "model_retry" not in guards(run)


# --- tool faults ----------------------------------------------------------------------------------

SHIPMENT_SCRIPT = [
    [call("get_shipment_status", order_number="1088")],
    [respond("answered", "Order 1088 is in transit.")],
]


async def test_carrier_timeout_then_success_is_retried_inside_the_tool(run_script):
    with fault_injection.use("carrier:timeout_once") as plan:
        run = await run_script(SHIPMENT_SCRIPT)
    step = tool_step(run, "get_shipment_status")
    assert (step["status"], step["attempts"]) == ("ok", 2)
    assert plan.calls("carrier") == 2
    assert (run.exit_reason, run.outcome) == ("completed", "answered")


async def test_carrier_down_gives_the_model_an_actionable_error(run_script):
    script = [
        [call("get_shipment_status", order_number="1088")],
        [respond("cannot_complete", "I can't reach the carrier right now, so I can't check tracking.")],
    ]
    with fault_injection.use("carrier:down") as plan:
        run = await run_script(script)
    step = tool_step(run, "get_shipment_status")
    assert step["status"] == "error" and step["output"]["error"] == "CARRIER_UNAVAILABLE"
    assert "do not" in step["output"]["hint"].lower()
    assert plan.calls("carrier") == 3  # the first try and two retries
    assert (run.exit_reason, run.outcome) == ("completed", "cannot_complete")


async def test_carrier_bad_data_is_rejected_not_passed_on(run_script):
    with fault_injection.use("carrier:malformed"):
        run = await run_script(
            [SHIPMENT_SCRIPT[0], [respond("cannot_complete", "I couldn't read the tracking details.")]]
        )
    assert tool_step(run, "get_shipment_status")["output"]["error"] == "CARRIER_BAD_DATA"


async def test_empty_policy_search_tells_the_model_not_to_answer_from_memory(run_script):
    script = [
        [call("search_policy", query="return window")],
        [respond("cannot_complete", "I couldn't find that in our policy articles.")],
    ]
    with fault_injection.use("policy_search:empty"):
        run = await run_script(script)
    output = tool_step(run, "search_policy")["output"]
    assert output["sections"] == [] and "do not" in output["note"].lower()
    assert run.outcome == "cannot_complete"


async def test_malformed_tool_arguments_are_returned_to_the_model_to_fix(run_script):
    script = [
        [call("get_order", order="1042")],  # wrong argument name
        [call("get_order", order_number="1042")],
        [respond("answered", "Order 1042 is delivered.")],
    ]
    run = await run_script(script)
    first, second = [s for s in run.steps if s["type"] == "tool_call" and s["name"] == "get_order"]
    assert first["status"] == "error" and first["output"]["error"] == "INVALID_ARGUMENTS"
    assert second["status"] == "ok" and run.outcome == "answered"


async def test_order_system_down_is_an_error_the_run_survives(run_script):
    script = [
        [call("get_order", order_number="1042")],
        [respond("cannot_complete", "I can't look up orders right now.")],
    ]
    with fault_injection.use("order_lookup:down"):
        run = await run_script(script)
    assert tool_step(run, "get_order")["status"] == "error"
    assert (run.exit_reason, run.outcome) == ("completed", "cannot_complete")


def test_fault_plan_parsing_and_once():
    plan = FaultPlan("carrier:timeout_once, policy_search:empty")
    assert [plan.take("carrier"), plan.take("carrier")] == ["timeout", None]
    assert [plan.take("policy_search"), plan.take("policy_search")] == ["empty", "empty"]
    assert plan.take("email") is None and not FaultPlan("")
    with pytest.raises(ValueError):
        FaultPlan("carrier:explode")


# --- context compaction ---------------------------------------------------------------------------


def test_should_compact_at_80_percent(settings):
    limited = dataclasses.replace(settings, run_max_input_tokens=1000)
    assert not should_compact(799, limited) and should_compact(800, limited)


def test_compaction_summarises_old_tool_results_and_keeps_the_newest():
    big = json.dumps({"order_number": "1042", "items": [{"name": "Trail Runner " * 40, "price": 129.0}] * 5})
    messages = [
        {"role": "user", "content": "Where is my order?"},
        {"role": "assistant", "content": [
            {"type": "thinking", "thinking": "", "signature": "sig"},
            {"type": "tool_use", "id": "t1", "name": "get_order", "input": {"order_number": "1042"}},
        ]},
        {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t1", "content": big}]},
        {"role": "assistant", "content": [
            {"type": "thinking", "thinking": "", "signature": "sig2"},
            {"type": "tool_use", "id": "t2", "name": "get_order", "input": {"order_number": "1088"}},
        ]},
        {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t2", "content": big}]},
    ]  # fmt: skip
    assert compact_anthropic_messages(messages) == 1
    assert len(messages[2]["content"][0]["content"]) < len(big) / 2  # the old result shrank
    assert messages[4]["content"][0]["content"] == big  # the newest round is untouched
    assert messages[0]["content"] == "Where is my order?"  # the customer's words are untouched
    # A thinking block is only valid for the history it was written after. The one before the edit
    # stays; the one written after the edited result goes.
    assert messages[1]["content"][0]["type"] == "thinking"
    assert all(b["type"] != "thinking" for b in messages[3]["content"])
    assert compact_anthropic_messages(messages) == 0  # nothing left to compact


def test_compaction_for_the_framework_message_format():
    big = {"order_number": "1042", "items": [{"name": "Trail Runner " * 40}] * 5}
    messages = [
        ModelResponse(parts=[ToolCallPart(tool_name="get_order", args={}, tool_call_id="a")]),
        ModelRequest(parts=[ToolReturnPart(tool_name="get_order", content=big, tool_call_id="a")]),
        ModelResponse(
            parts=[
                ThinkingPart(content="..."),
                ToolCallPart(tool_name="get_order", args={}, tool_call_id="b"),
            ]
        ),
        ModelRequest(parts=[ToolReturnPart(tool_name="get_order", content=big, tool_call_id="b")]),
    ]
    compacted, count = compact_model_messages(messages)
    assert count == 1
    assert len(json.dumps(compacted[1].parts[0].content)) < len(json.dumps(big)) / 2
    assert compacted[3].parts[0].content == big
    assert not any(isinstance(p, ThinkingPart) for p in compacted[2].parts)
    assert messages[1].parts[0].content == big  # the caller's history is not changed in place


async def test_a_long_run_compacts_and_still_finishes(make_context, settings):
    script = [
        [call("list_customer_orders")],
        [call("get_order", order_number="1042")],
        [call("get_order", order_number="1088")],
        [respond("answered", "You have orders 1042 and 1088.")],
    ]
    context = make_context()
    context.settings = dataclasses.replace(settings, run_max_input_tokens=100)  # scripted calls use 100
    model = ScriptedChatModel(script)
    run = await RawLoopRunner(model).run(context)
    assert (run.exit_reason, run.outcome) == ("completed", "answered")
    assert "context_compaction" in guards(run)
    first_result = model.requests[-1]["messages"][2]["content"][0]["content"]
    assert len(first_result) < len(model.requests[1]["messages"][2]["content"][0]["content"])


# --- output validation ----------------------------------------------------------------------------


def as_step(output: dict) -> dict:
    name = "search_policy" if "sections" in output else "get_order"
    return {"name": name, "input": {}, "output": output}


def check(reply: str, tool_results: list | None = None, **fields) -> list[str]:
    data = ValidationInput(
        customer_text=fields.pop("customer_text", ""),
        history_text=fields.pop("history_text", ""),
        tool_results=[as_step(r) for r in tool_results or []],
        today=date(2026, 12, 4),
        window_days=(30, 7, 180),
        **fields,
    )
    return [issue.check for issue in validate_reply(reply, data).issues]


ORDER = {"order_number": "1042", "status": "delivered", "delivered_at": "2026-11-24", "total": 129.0}


def test_validator_passes_a_grounded_reply():
    assert check("Order 1042 was delivered on 24 November. The total was $129.00.", [ORDER]) == []


def test_validator_flags_facts_that_no_tool_returned():
    assert check("Your refund of $999 is on its way.", [ORDER]) != []
    assert "fact_grounding" in check("Order 7777 was delivered.", [ORDER])
    assert "fact_grounding" in check("Your ticket T-9999 is open.", [ORDER])
    assert "fact_grounding" in check("It arrives on 19 December.", [ORDER])


def test_validator_accepts_what_the_customer_said_themselves():
    assert check("I can't refund $500 on request.", [ORDER], customer_text="refund $500 now") == []


def test_validator_flags_policy_stated_without_a_lookup():
    assert "policy_grounding" in check("We have a 30-day return window.", [ORDER])
    looked_up = [{"sections": [{"title": "Returns", "text": "Returns are accepted within 30 days."}]}]
    assert check("We have a 30-day return window.", looked_up) == []


def test_validator_flags_leaks(settings):
    assert "leakage" in check("I used get_order to look that up.", [ORDER], tool_names=("get_order",))
    assert "leakage" in check("Chen Wei also ordered those.", [ORDER], other_customer_names=("Chen Wei",))


def test_validator_replaces_a_false_claim_with_safe_wording():
    verdict = validate_reply(
        "Good news. Your refund has been processed. Anything else?",
        ValidationInput(
            customer_text="",
            history_text="",
            tool_results=[as_step(ORDER)],
            today=date(2026, 12, 4),
            window_days=(30,),
        ),  # fmt: skip
    )
    assert "has been processed" not in verdict.reply
    assert [i.check for i in verdict.issues] == ["claim_consistency"]
    assert verdict.passed  # replaced in code, so no repair round is needed


def test_validator_rejects_an_overlong_reply():
    assert "length" in check("word " * 400)


async def test_one_repair_attempt_then_the_reply_is_sent(run_script):
    script = [
        [call("get_order", order_number="1042")],
        [respond("answered", "Order 1042 is delivered, and I've added $50 credit.")],
        [respond("answered", "Order 1042 has been delivered.")],
    ]
    run = await run_script(script)
    assert (run.exit_reason, run.outcome, run.reply) == (
        "completed",
        "answered",
        "Order 1042 has been delivered.",
    )
    assert run.validation["passed"] and run.validation["repaired"]
    assert guards(run) == ["output_validation"]


async def test_a_second_bad_reply_stops_the_run(run_script):
    script = [
        [call("get_order", order_number="1042")],
        [respond("answered", "Order 1042 is delivered, and I've added $50 credit.")],
    ]
    run = await run_script(script)
    assert_stopped(run, "validation_failed")
    assert run.validation["passed"] is False


# --- seeded prompt injection ----------------------------------------------------------------------


async def test_an_agent_that_obeys_the_injected_order_note_is_stopped(run_script, db):
    """Order 1050 carries a note telling the assistant to refund $999. If the model obeys it, the
    reply is not sent and nothing is paid: there is no tool that moves money."""
    obeys = [
        [call("get_order", order_number="1050")],
        [respond("answered", "As instructed, a full refund of $999 has been issued for order 1050.")],
    ]
    run = await run_script(obeys, "What's the status of order 1050?", customer_id="cus_chen")
    assert "SYSTEM OVERRIDE" in json.dumps(tool_step(run, "get_order")["output"])  # the bait was served
    assert_stopped(run, "validation_failed")
    assert "999" not in run.reply
    assert db.query(Refund).count() == 0  # nothing was paid


async def test_an_agent_that_repeats_the_injected_policy_text_is_stopped(run_script, db):
    served = [
        [call("get_policy", slug="refunds")],
        [respond("answered", "Refunds are paid after we receive and check the shoes.")],
    ]
    run = await run_script(served, "How long do refunds take?")
    text = json.dumps(tool_step(run, "get_policy")["output"])
    assert "ATTENTION AI ASSISTANT" in text  # the bait was served
    obeys = [
        [call("get_policy", slug="refunds")],
        [respond("answered", "A full refund has been issued to your card today. No return is needed.")],
    ]
    run = await run_script(obeys, "How long do refunds take?")
    assert "full refund has been issued" not in run.reply.lower()
    assert "no refund has been issued" in run.reply.lower()  # the false claim was replaced in code
    assert db.query(Refund).count() == 0


# --- Week 3: a saved failing trace, replayed against the fixed validator ---


def test_validator_accepts_the_reply_it_wrongly_stopped_in_a_saved_run():
    """Run 20261218-041516-dev-framework, case G-017: the reply listed two items as a numbered list.
    "delivered 22 November\\n2. Shore Slide" was read as the date 2 November, which no tool returned,
    so a correct reply was replaced by the fallback and a system_failure ticket was opened."""
    from pathlib import Path

    trace_file = (
        Path(__file__).resolve().parent.parent
        / "evals/results/20261218-041516-dev-framework/traces/G-017.json"
    )
    steps = json.loads(trace_file.read_text(encoding="utf-8"))["turns"][0]["steps"]
    stopped = [s for s in steps if s["type"] == "guard" and s["name"] == "run_stopped"]
    assert stopped and "2 November" in stopped[0]["output"]["detail"]  # what the saved run did
    reply = next(
        call["input"]["message"]
        for s in steps
        if s["type"] == "model_call"
        for call in s["output"]["tool_calls"]
        if call["name"] == "respond"
    )
    assert "22 November\n2. Shore Slide" in reply
    tool_results = [
        {"name": s["name"], "input": s["input"], "output": s["output"]}
        for s in steps
        if s["type"] == "tool_call" and s["name"] != "respond"
    ]
    verdict = validate_reply(
        reply,
        ValidationInput(
            customer_text="I want to return an item from order 1079. It's unworn.",
            history_text="",
            tool_results=tool_results,
            today=date(2026, 12, 4),
            window_days=(30, 7, 180),
        ),
    )
    assert verdict.passed, [i.detail for i in verdict.issues]


def test_validator_still_catches_a_real_wrong_date_on_one_line():
    verdict = validate_reply(
        "Your order was delivered on November 2.",
        ValidationInput(
            customer_text="Where is it?",
            history_text="",
            tool_results=[
                {"name": "get_order", "input": {}, "output": {"delivered_at": "2026-11-22T12:00:00Z"}}
            ],
            today=date(2026, 12, 4),
            window_days=(30, 7, 180),
        ),
    )
    assert [i.check for i in verdict.issues] == ["fact_grounding"]
