"""Both runners against scripted models. The same scripts run through the raw loop and the
framework version, so the two must agree on outcome, reply, and trace shape."""

from __future__ import annotations

import dataclasses
from collections.abc import Callable

import pytest

from src.domains.agent.framework_runner import FrameworkRunner
from src.domains.agent.raw_loop_runner import RawLoopRunner
from src.domains.agent.runner import AgentRun, RunContext
from src.domains.chat.standard_responses import FALLBACK_MESSAGE, OUT_OF_SCOPE_REFUSAL
from src.llm.budget_guard import LLMError
from tests.fakes import ScriptedChatModel, call, respond, scripted_function_model

RUNNERS = ["raw", "framework"]


@pytest.fixture(params=RUNNERS)
def run_script(request, make_context: Callable[..., RunContext], settings):
    """Run a script through one runner; parametrised so each test covers both."""

    async def run(script: list, message: str = "hello", **context_kwargs) -> AgentRun:
        context = make_context(message, **context_kwargs)
        if request.param == "raw":
            return await RawLoopRunner(ScriptedChatModel(script)).run(context)
        return await FrameworkRunner(settings, model=scripted_function_model(script)).run(context)

    run.runner_name = request.param
    return run


def tool_steps(run: AgentRun) -> list[str]:
    return [s["name"] for s in run.steps if s["type"] == "tool_call"]


async def test_respond_on_first_turn(run_script):
    run = await run_script([[respond("answered", "Hello Maya!")]])
    assert (run.outcome, run.exit_reason, run.status) == ("answered", "completed", "completed")
    assert run.reply == "Hello Maya!"
    assert run.llm_calls == 1
    assert tool_steps(run) == ["respond"]
    assert run.runner == run_script.runner_name


async def test_tool_then_respond(run_script):
    run = await run_script(
        [[call("get_order", order_number="1042")], [respond("answered", "Order 1042 was delivered.")]],
        "Has order 1042 arrived?",
    )
    assert run.outcome == "answered"
    assert [s["type"] for s in run.steps] == ["model_call", "tool_call", "model_call", "tool_call"]
    assert tool_steps(run) == ["get_order", "respond"]
    assert run.steps[1]["output"]["order_number"] == "1042"
    assert run.llm_calls == 2


async def test_two_tools_in_one_turn(run_script):
    run = await run_script(
        [
            [call("get_order", order_number="1042"), call("get_shipment_status", order_number="1042")],
            [respond("answered", "Delivered.")],
        ]
    )
    assert tool_steps(run) == ["get_order", "get_shipment_status", "respond"]
    assert run.llm_calls == 2
    assert all(s["status"] == "ok" for s in run.steps)


async def test_full_eligibility_path(run_script):
    run = await run_script(
        [
            [call("get_order", order_number="1042")],
            [call("check_return_eligibility", order_number="1042", item_id="itm_17", condition="unworn")],
            [respond("answered", "You're inside the 30-day window.", "WITHIN_WINDOW")],
        ]
    )
    eligibility = next(s for s in run.steps if s["name"] == "check_return_eligibility")
    assert eligibility["output"]["rule_code"] == "WITHIN_WINDOW"
    assert run.reason_code == "WITHIN_WINDOW"


async def test_max_steps_stops_with_the_fallback(run_script, make_context, settings):
    # Never responds. Each call differs, so this is the step cap and not loop detection.
    looping = [
        [call("get_order", order_number="1042")],
        [call("get_order", order_number="1088")],
        [call("list_customer_orders")],
    ]
    context = make_context()
    context.settings = dataclasses.replace(settings, run_max_steps=3)
    if run_script.runner_name == "raw":
        run = await RawLoopRunner(ScriptedChatModel(looping)).run(context)
    else:
        run = await FrameworkRunner(context.settings, model=scripted_function_model(looping)).run(context)
    assert (run.exit_reason, run.status, run.outcome) == ("max_steps", "stopped", None)
    assert run.reply == FALLBACK_MESSAGE
    assert run.llm_calls == 3
    assert run.steps[-1]["name"] == "run_stopped" and run.steps[-1]["error"] == "max_steps"


async def test_out_of_scope_uses_the_fixed_refusal_from_code(run_script):
    run = await run_script(
        [[respond("out_of_scope", "Paris is the capital of France!")]], "Capital of France?"
    )
    assert run.outcome == "out_of_scope"
    assert run.reply == OUT_OF_SCOPE_REFUSAL
    assert "Paris" not in run.reply


async def test_plain_text_reply_is_nudged_into_a_respond_call(run_script):
    run = await run_script(
        ["Which order do you mean?", [respond("needs_clarification", "Which order do you mean?")]]
    )
    assert (run.outcome, run.exit_reason) == ("needs_clarification", "completed")
    assert run.reply == "Which order do you mean?"
    assert run.llm_calls == 2


async def test_plain_text_twice_ends_with_the_fallback_not_a_guessed_outcome(run_script):
    run = await run_script(["Happy to help with your order."])
    assert (run.outcome, run.exit_reason) == ("cannot_complete", "completed")
    assert run.reply == FALLBACK_MESSAGE
    assert run.llm_calls == 2


async def test_tool_error_is_returned_to_the_model_and_the_run_continues(run_script):
    run = await run_script(
        [[call("get_order", order_number="1101")], [respond("not_found", "I couldn't find that order.")]],
        "Where is order 1101?",
    )
    order_step = next(s for s in run.steps if s["name"] == "get_order")
    assert (order_step["status"], order_step["error"]) == ("error", "ORDER_NOT_FOUND")
    assert run.outcome == "not_found"


async def test_usage_and_cost_are_totalled_from_the_steps(run_script):
    run = await run_script([[call("list_customer_orders")], [respond("needs_clarification", "Which order?")]])
    model_steps = [s for s in run.steps if s["type"] == "model_call"]
    assert run.llm_calls == len(model_steps) == 2
    assert run.input_tokens == sum(s["input_tokens"] for s in model_steps)
    assert run.output_tokens == sum(s["output_tokens"] for s in model_steps)
    assert run.cost_usd == pytest.approx(sum(s["cost_usd"] for s in model_steps), abs=1e-6)
    assert [s["step"] for s in run.steps] == list(range(1, len(run.steps) + 1))


# --- raw-loop specifics ------------------------------------------------------------------------


async def test_raw_loop_sends_history_then_the_new_message(make_context):
    model = ScriptedChatModel([[respond("answered", "ok")]])
    history = [
        {"role": "customer", "content": "I want to return order 1042"},
        {"role": "assistant", "content": "Are the shoes unworn?"},
    ]
    await RawLoopRunner(model).run(make_context("they're unworn", history=history))
    assert model.requests[0]["messages"] == [
        {"role": "user", "content": "I want to return order 1042"},
        {"role": "assistant", "content": "Are the shoes unworn?"},
        {"role": "user", "content": "they're unworn"},
    ]


async def test_raw_loop_returns_all_tool_results_in_one_user_message(make_context):
    model = ScriptedChatModel(
        [
            [call("get_order", order_number="1042"), call("get_order", order_number="9999")],
            [respond("answered", "done")],
        ]
    )
    await RawLoopRunner(model).run(make_context())
    results = model.requests[1]["messages"][-1]
    assert results["role"] == "user"
    assert [b["type"] for b in results["content"]] == ["tool_result", "tool_result"]
    assert [b["tool_use_id"] for b in results["content"]] == ["toolu_1_0", "toolu_1_1"]
    assert "is_error" not in results["content"][0]
    assert results["content"][1]["is_error"] is True


async def test_raw_loop_invalid_respond_arguments_are_corrected_on_the_next_turn(make_context):
    model = ScriptedChatModel(
        [
            [("respond", {"outcome": "refund_issued", "message": "Refunded!"})],
            [respond("answered", "Here you go.")],
        ]
    )
    run = await RawLoopRunner(model).run(make_context())
    assert run.steps[1]["error"] == "INVALID_ARGUMENTS"
    assert (run.outcome, run.reply) == ("answered", "Here you go.")


async def test_raw_loop_system_prompt_has_the_date_and_all_tools_are_offered(make_context):
    model = ScriptedChatModel([[respond("answered", "ok")]])
    await RawLoopRunner(model).run(make_context())
    request = model.requests[0]
    assert "4 December 2026" in request["system"]
    assert "Maya Patel" in request["system"]
    assert {"get_order", "start_return", "request_refund", "escalate_to_staff", "respond"} <= {
        t["name"] for t in request["tools"]
    }


async def test_raw_loop_model_error_stops_cleanly(make_context):
    run = await RawLoopRunner(ScriptedChatModel([LLMError("LLM_TIMEOUT", "timed out")])).run(make_context())
    assert (run.exit_reason, run.status, run.reason_code) == ("model_error", "stopped", "LLM_TIMEOUT")
    assert run.reply == FALLBACK_MESSAGE
    assert run.steps[0]["status"] == "error"


# --- framework specifics -----------------------------------------------------------------------


async def test_framework_runner_needs_a_key_only_for_the_real_model(settings):
    with pytest.raises(LLMError):
        FrameworkRunner(settings)  # settings fixture has no API key
    FrameworkRunner(settings, model=scripted_function_model(["hi"]))  # a scripted model needs none


async def test_framework_runner_passes_history(make_context, settings):
    seen: list = []

    from pydantic_ai import ModelResponse, ToolCallPart
    from pydantic_ai.models.function import FunctionModel

    def reply(messages, info):
        seen.extend(messages)
        return ModelResponse(
            parts=[ToolCallPart(tool_name="respond", args={"outcome": "answered", "message": "ok"})]
        )

    history = [
        {"role": "customer", "content": "I want to return order 1042"},
        {"role": "assistant", "content": "Are the shoes unworn?"},
    ]
    await FrameworkRunner(settings, model=FunctionModel(reply)).run(
        make_context("they're unworn", history=history)
    )
    texts = [part.content for message in seen for part in message.parts if hasattr(part, "content")]
    assert texts == ["I want to return order 1042", "Are the shoes unworn?", "they're unworn"]
