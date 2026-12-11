"""The hand-written agent loop: no framework, one Messages API call per step.

    send: system prompt + recent turns + customer message + tool definitions
    before each model call: cost and time caps, context compaction, then the call with retries
    model -> tool request(s) -> executor: validate -> loop / error guard -> run -> result -> loop
    model -> respond(...)    -> output validation -> exit, or one repair attempt

Kept in the repo next to `FrameworkRunner` so the two can be compared on the same golden set.
"""

from __future__ import annotations

import asyncio
import json

from src.core.retry import retry_async
from src.domains.agent.agent_state import RunGuard, RunStopped
from src.domains.agent.compaction import compact_anthropic_messages, should_compact
from src.domains.agent.loop_support import ReplyValidator, build_user_message
from src.domains.agent.runner import AgentRun, RunContext
from src.domains.agent.tool_executor import ToolExecutor
from src.domains.agent.tool_registry import ToolRegistry, build_registry
from src.domains.agent.tools.respond import RESPOND_TOOL_NAME, RespondInput
from src.domains.agent.trace import TraceRecorder
from src.domains.chat.prompts import build_system_prompt
from src.domains.chat.standard_responses import FALLBACK_MESSAGE, OUT_OF_SCOPE_REFUSAL
from src.llm.budget_guard import LLMError
from src.llm.chat_model import ChatModel, ModelTurn


def history_to_messages(history: list[dict], message: str) -> list[dict]:
    """Earlier turns as plain text, then the new customer message."""
    messages = [
        {"role": "user" if turn["role"] == "customer" else "assistant", "content": turn["content"]}
        for turn in history
        if turn["role"] in ("customer", "assistant") and turn["content"]
    ]
    messages.append({"role": "user", "content": message})
    return messages


RESPOND_NUDGE = (
    "Your reply was not sent: replies only reach the customer through the respond tool. Call respond "
    "now with that message and the outcome that fits it."
)


def final_reply(args: RespondInput) -> tuple[str, str]:
    """(outcome, reply). Out-of-scope replies use the fixed wording from code, not the model's."""
    if args.outcome == "out_of_scope":
        return args.outcome, OUT_OF_SCOPE_REFUSAL
    return args.outcome, args.message.strip()


class RawLoopRunner:
    name = "raw"

    def __init__(self, model: ChatModel, registry: ToolRegistry | None = None) -> None:
        self.model = model
        self.registry = registry or build_registry()

    async def aclose(self) -> None:
        close = getattr(self.model, "aclose", None)
        if close:
            await close()

    async def _complete(
        self, context: RunContext, trace: TraceRecorder, guard: RunGuard, **request: object
    ) -> ModelTurn:
        """One model call: retried with backoff on transient errors, inside the run's time cap."""

        def on_retry(attempt: int, exc: BaseException) -> None:
            code = getattr(exc, "code", "LLM_ERROR")
            trace.add_guard(
                "model_retry",
                detail={"attempt": attempt, "error": f"{code}: {exc}"},
                status="error",
                error=code,
            )

        try:
            async with asyncio.timeout(max(guard.remaining_seconds(), 0.001)):
                return await retry_async(
                    lambda: self.model.complete(**request),
                    retries=context.settings.llm_max_retries,
                    should_retry=lambda exc: isinstance(exc, LLMError) and exc.retryable,
                    on_retry=on_retry,
                )
        except TimeoutError as exc:
            raise RunStopped("timeout", f"{context.settings.run_timeout_seconds:g}s cap reached") from exc

    async def run(self, context: RunContext) -> AgentRun:
        trace = TraceRecorder(runner=self.name, model=self.model.model)
        guard = RunGuard(context.settings)
        executor = ToolExecutor(self.registry, context, trace, guard)
        system = build_system_prompt(context.customer_name, context.clock.now().date(), context.settings)
        validator = ReplyValidator(context, trace, system, self.registry)
        tools = self.registry.to_anthropic()
        try:
            return await self._loop(context, trace, guard, executor, validator, system, tools)
        except RunStopped as stopped:
            # A limit was hit: stop cleanly. The pipeline adds the fallback wording and a staff ticket.
            return trace.stop(stopped, FALLBACK_MESSAGE)

    async def _loop(
        self,
        context: RunContext,
        trace: TraceRecorder,
        guard: RunGuard,
        executor: ToolExecutor,
        validator: ReplyValidator,
        system: str,
        tools: list[dict],
    ) -> AgentRun:
        messages = history_to_messages(context.history, build_user_message(context, executor))
        nudged = False
        for _ in range(context.settings.run_max_steps):
            guard.before_model_call(trace.cost_usd)
            if should_compact(trace.last_input_tokens(), context.settings):
                compacted = compact_anthropic_messages(messages)
                if compacted:
                    trace.add_guard(
                        "context_compaction",
                        detail={
                            "tool_results_compacted": compacted,
                            "last_input_tokens": trace.last_input_tokens(),
                            "limit": context.settings.run_max_input_tokens,
                        },
                    )
            try:
                turn = await self._complete(
                    context, trace, guard, system=system, messages=messages, tools=tools
                )
            except LLMError as exc:
                trace.add_model_call(
                    text="", tool_calls=[], stop_reason=None, input_tokens=0, output_tokens=0,
                    cost_usd=0.0, latency_ms=None, status="error", error=f"{exc.code}: {exc.message}",
                )  # fmt: skip
                return trace.finish(
                    outcome=None, exit_reason="model_error", reply=FALLBACK_MESSAGE, reason_code=exc.code
                )

            trace.add_model_call(
                text=turn.text,
                tool_calls=[{"name": c.name, "input": c.input} for c in turn.tool_calls],
                stop_reason=turn.stop_reason,
                input_tokens=turn.input_tokens,
                output_tokens=turn.output_tokens,
                cost_usd=turn.cost_usd,
                latency_ms=turn.latency_ms,
            )

            if turn.stop_reason == "refusal":
                return trace.finish(
                    outcome="cannot_complete", exit_reason="completed", reply=FALLBACK_MESSAGE,
                    reason_code="MODEL_REFUSAL",
                )  # fmt: skip

            if not turn.tool_calls:
                # The model wrote plain text instead of calling respond, so the reply has no typed
                # outcome. Ask once for the respond call; never guess the outcome in code.
                if nudged or not turn.text.strip():
                    return trace.finish(
                        outcome="cannot_complete", exit_reason="completed", reply=FALLBACK_MESSAGE,
                        reason_code="NO_RESPOND_CALL",
                    )  # fmt: skip
                nudged = True
                messages.append({"role": "assistant", "content": turn.content})
                messages.append({"role": "user", "content": RESPOND_NUDGE})
                continue

            # Keep the assistant turn exactly as returned (thinking blocks included), then answer
            # every tool_use block in a single user message.
            messages.append({"role": "assistant", "content": turn.content})
            results = []
            final: RespondInput | None = None
            final_block: dict | None = None
            for call in turn.tool_calls:
                result = executor.execute(call.name, call.input)
                block = {
                    "type": "tool_result",
                    "tool_use_id": call.id,
                    "content": json.dumps(result.output, ensure_ascii=False),
                }
                if not result.ok:
                    block["is_error"] = True
                if call.name == RESPOND_TOOL_NAME and result.ok and isinstance(result.args, RespondInput):
                    if final is None:
                        final, final_block = result.args, block
                results.append(block)

            if final is not None and final_block is not None:
                outcome, reply = final_reply(final)
                if outcome != "out_of_scope":  # the fixed refusal is code wording; nothing to check
                    verdict = validator.check(reply)
                    if not verdict.passed:
                        if validator.repaired:
                            raise RunStopped("validation_failed", verdict.repair_issues[0].detail)
                        # One repair: the reply goes back to the model with what was wrong.
                        validator.repaired = True
                        final_block["content"] = verdict.feedback()
                        final_block["is_error"] = True
                        messages.append({"role": "user", "content": results})
                        continue
                    reply = verdict.reply
                return trace.finish(
                    outcome=outcome, exit_reason="completed", reply=reply, reason_code=final.reason_code
                )
            messages.append({"role": "user", "content": results})

        return trace.stop(
            RunStopped("max_steps", f"{context.settings.run_max_steps} model calls"), FALLBACK_MESSAGE
        )
