"""The same agent loop on Pydantic AI (chosen in the Week 1 spikes; see DECISIONS.md).

The framework owns the loop: calling the model, dispatching tool calls, validating the typed
`respond` output, and counting requests. Everything else is shared with `RawLoopRunner`: the tool
registry and executor, the system prompt, the trace format, the fixed wording, and the harness guards.

Where each guard plugs into the framework:
- cost cap, time cap, context compaction, and model retries: `HarnessModel`, a thin wrapper every model
  request passes through.
- loop detection and the error counter: the shared `ToolExecutor`, called from each tool function.
- output validation with one repair: an output validator that raises `ModelRetry` with the feedback.
- step cap: the framework's own request limit.
"""

from __future__ import annotations

import asyncio
import os
from typing import Any

os.environ.setdefault("PYDANTIC_AI_NO_BANNER", "1")  # keep CLI and eval output clean

from anthropic import AsyncAnthropic  # noqa: E402
from pydantic_ai import (  # noqa: E402
    Agent,
    CallToolsNode,
    ModelAPIError,
    ModelHTTPError,
    ModelRequest,
    ModelResponse,
    ModelRetry,
    ModelTimeoutError,
    TextPart,
    Tool,
    ToolCallPart,
    ToolOutput,
    UnexpectedModelBehavior,
    UsageLimitExceeded,
    UsageLimits,
    UserPromptPart,
)
from pydantic_ai.models import Model  # noqa: E402
from pydantic_ai.models.anthropic import AnthropicModel, AnthropicModelSettings  # noqa: E402
from pydantic_ai.models.wrapper import WrapperModel  # noqa: E402
from pydantic_ai.providers.anthropic import AnthropicProvider  # noqa: E402

from src.core.config import Settings  # noqa: E402
from src.core.retry import retry_async  # noqa: E402
from src.domains.agent.agent_state import RunGuard, RunStopped  # noqa: E402
from src.domains.agent.compaction import compact_model_messages, should_compact  # noqa: E402
from src.domains.agent.loop_support import ReplyValidator, build_user_message  # noqa: E402
from src.domains.agent.raw_loop_runner import final_reply  # noqa: E402
from src.domains.agent.runner import AgentRun, RunContext  # noqa: E402
from src.domains.agent.tool_executor import ToolExecutor  # noqa: E402
from src.domains.agent.tool_registry import ToolRegistry, ToolSpec, build_registry  # noqa: E402
from src.domains.agent.tools.respond import RESPOND_TOOL_NAME, RespondInput  # noqa: E402
from src.domains.agent.trace import TraceRecorder  # noqa: E402
from src.domains.chat.prompts import build_system_prompt  # noqa: E402
from src.domains.chat.standard_responses import FALLBACK_MESSAGE  # noqa: E402
from src.llm.budget_guard import BudgetGuard, LLMError  # noqa: E402
from src.llm.chat_model import RETRYABLE_STATUS, require_api_key  # noqa: E402
from src.llm.cost_tracker import UsageLedger, cost_usd  # noqa: E402


def history_to_model_messages(history: list[dict]) -> list[ModelRequest | ModelResponse]:
    messages: list[ModelRequest | ModelResponse] = []
    for turn in history:
        if not turn["content"]:
            continue
        if turn["role"] == "customer":
            messages.append(ModelRequest(parts=[UserPromptPart(content=turn["content"])]))
        elif turn["role"] == "assistant":
            messages.append(ModelResponse(parts=[TextPart(content=turn["content"])]))
    return messages


def is_transient(exc: BaseException) -> bool:
    """Worth a retry: a timeout, a dropped connection, a 429, or a 5xx."""
    if isinstance(exc, ModelHTTPError):
        return exc.status_code in RETRYABLE_STATUS or exc.status_code >= 500
    return isinstance(exc, ModelAPIError)  # timeouts and connection errors


class HarnessModel(WrapperModel):
    """Every model request of one run goes through here: caps, compaction, then the call with retries."""

    def __init__(self, wrapped: Model, *, guard: RunGuard, trace: TraceRecorder, settings: Settings) -> None:
        super().__init__(wrapped)
        self._guard = guard
        self._trace = trace
        self._settings = settings
        self._compaction_logged = False

    async def request(
        self, messages: Any, model_settings: Any, model_request_parameters: Any
    ) -> ModelResponse:
        self._guard.before_model_call(self._trace.cost_usd)
        if should_compact(self._trace.last_input_tokens(), self._settings):
            messages, compacted = compact_model_messages(messages)
            if compacted and not self._compaction_logged:
                self._compaction_logged = True
                self._trace.add_guard(
                    "context_compaction",
                    detail={
                        "tool_results_compacted": compacted,
                        "last_input_tokens": self._trace.last_input_tokens(),
                        "limit": self._settings.run_max_input_tokens,
                    },
                )

        def on_retry(attempt: int, exc: BaseException) -> None:
            self._trace.add_guard(
                "model_retry",
                detail={"attempt": attempt, "error": f"{type(exc).__name__}: {exc}"[:300]},
                status="error",
                error=type(exc).__name__,
            )

        return await retry_async(
            lambda: self.wrapped.request(messages, model_settings, model_request_parameters),
            retries=self._settings.llm_max_retries,
            should_retry=is_transient,
            on_retry=on_retry,
        )


class FrameworkRunner:
    name = "framework"

    def __init__(
        self,
        settings: Settings,
        model: Model | None = None,
        registry: ToolRegistry | None = None,
        source: str = "framework",
        ledger: UsageLedger | None = None,
    ) -> None:
        """`model` is injected by tests (a scripted FunctionModel); otherwise Anthropic is used."""
        self.settings = settings
        self.registry = registry or build_registry()
        self._source = source
        self._is_real_model = model is None
        self._ledger = ledger or UsageLedger()
        self._budget = BudgetGuard(self._ledger, settings.total_cost_budget_usd)
        self._client: AsyncAnthropic | None = None
        if model is None:
            # The same client settings as the raw loop, so the comparison between runners is fair.
            # The SDK's retries are off: `HarnessModel` retries, so each attempt is in the trace.
            self._client = AsyncAnthropic(
                api_key=require_api_key(settings),
                timeout=settings.llm_timeout_seconds,
                max_retries=0,
            )
            model = AnthropicModel(
                settings.llm_model,
                provider=AnthropicProvider(anthropic_client=self._client),
                # No temperature: claude-haiku-5-5 rejects non-default sampling parameters.
                settings=AnthropicModelSettings(
                    max_tokens=settings.llm_max_tokens,
                    anthropic_effort=settings.llm_effort,  # type: ignore[typeddict-item]
                ),
            )
        self._model: Model = model
        self.model_name = settings.llm_model if self._is_real_model else self._model.model_name

    async def aclose(self) -> None:
        if self._client is not None:
            await self._client.close()

    def _tool(self, spec: ToolSpec, executor: ToolExecutor) -> Tool:
        async def call(**kwargs: Any) -> dict:
            # Validation, the ownership check, and the trace step all happen in the shared executor.
            return executor.execute(spec.name, kwargs).output

        # sequential: handlers share one database session, so they must not run concurrently.
        return Tool.from_schema(
            call,
            name=spec.name,
            description=spec.description,
            json_schema=spec.input_schema(),
            sequential=True,
        )

    def _record_model_call(self, trace: TraceRecorder, response: ModelResponse) -> None:
        usage = response.usage
        input_tokens = usage.input_tokens + usage.cache_write_tokens + usage.cache_read_tokens
        if self._is_real_model:
            cost = self._ledger.record(
                model=self.model_name, source=self._source, input_tokens=input_tokens,
                output_tokens=usage.output_tokens,
            )  # fmt: skip
        else:
            cost = cost_usd(self.model_name, input_tokens, usage.output_tokens)
        duration = getattr(response, "duration", None)
        trace.add_model_call(
            text="".join(p.content for p in response.parts if isinstance(p, TextPart)),
            tool_calls=[
                {"name": p.tool_name, "input": p.args_as_dict()}
                for p in response.parts
                if isinstance(p, ToolCallPart)
            ],
            stop_reason=response.finish_reason,
            input_tokens=input_tokens,
            output_tokens=usage.output_tokens,
            cost_usd=cost,
            latency_ms=int(duration.total_seconds() * 1000) if duration else None,
        )

    async def run(self, context: RunContext) -> AgentRun:
        trace = TraceRecorder(runner=self.name, model=self.model_name)
        guard = RunGuard(context.settings)
        executor = ToolExecutor(self.registry, context, trace, guard)
        respond_spec = self.registry.get(RESPOND_TOOL_NAME)
        system = build_system_prompt(context.customer_name, context.clock.now().date(), context.settings)
        validator = ReplyValidator(context, trace, system, self.registry)
        checked: dict[str, str] = {}  # the validated reply, after any code replacements
        agent: Agent[None, RespondInput] = Agent(
            HarnessModel(self._model, guard=guard, trace=trace, settings=context.settings),
            instructions=system,
            tools=[self._tool(spec, executor) for spec in self.registry.all() if not spec.is_terminal],
            # The typed terminal tool is the only way to finish. If the model writes plain text, the
            # framework asks once for the respond call (the raw loop does the same by hand).
            output_type=[
                ToolOutput(
                    RespondInput,
                    name=RESPOND_TOOL_NAME,
                    description=respond_spec.description if respond_spec else None,
                    max_retries=2,  # one nudge for a plain-text reply, one repair after validation
                ),
            ],
        )

        @agent.output_validator
        def check_reply(output: RespondInput) -> RespondInput:
            if output.outcome == "out_of_scope":  # the fixed refusal is code wording; nothing to check
                return output
            verdict = validator.check(output.message.strip())
            if verdict.passed:
                checked["reply"] = verdict.reply
                return output
            if validator.repaired:
                raise RunStopped("validation_failed", verdict.repair_issues[0].detail)
            validator.repaired = True  # one repair: the reply goes back with what was wrong
            raise ModelRetry(verdict.feedback())

        def fail(code: str, detail: str) -> AgentRun:
            trace.add_model_call(
                text="", tool_calls=[], stop_reason=None, input_tokens=0, output_tokens=0, cost_usd=0.0,
                latency_ms=None, status="error", error=f"{code}: {detail}"[:300],
            )  # fmt: skip
            return trace.finish(
                outcome=None, exit_reason="model_error", reply=FALLBACK_MESSAGE, reason_code=code
            )

        try:
            if self._is_real_model:
                self._budget.check()
            user_message = build_user_message(context, executor)
            async with asyncio.timeout(max(context.settings.run_timeout_seconds, 0.001)):
                async with agent.iter(
                    user_message,
                    message_history=history_to_model_messages(context.history),
                    usage_limits=UsageLimits(request_limit=context.settings.run_max_steps),
                ) as run:
                    async for node in run:
                        # A CallToolsNode carries the model response that was just received; record
                        # it before the node runs its tools, so trace steps stay in execution order.
                        if isinstance(node, CallToolsNode):
                            self._record_model_call(trace, node.model_response)
            output = run.result.output if run.result else None
        except RunStopped as stopped:
            return trace.stop(stopped, FALLBACK_MESSAGE)
        except TimeoutError:
            return trace.stop(
                RunStopped("timeout", f"{context.settings.run_timeout_seconds:g}s cap reached"),
                FALLBACK_MESSAGE,
            )
        except UsageLimitExceeded:
            return trace.stop(
                RunStopped("max_steps", f"{context.settings.run_max_steps} model calls"), FALLBACK_MESSAGE
            )
        except LLMError as exc:
            return fail(exc.code, exc.message)
        except ModelTimeoutError as exc:
            return fail("LLM_TIMEOUT", str(exc))
        except ModelAPIError as exc:
            return fail("LLM_ERROR", str(exc))
        except UnexpectedModelBehavior as exc:
            trace.steps.append(
                {
                    "step": len(trace.steps) + 1,
                    "type": "tool_call",
                    "name": RESPOND_TOOL_NAME,
                    "input": None,
                    "output": {"error": "INVALID_OUTPUT", "hint": str(exc)[:300]},
                    "status": "error",
                    "error": "INVALID_OUTPUT",
                    "latency_ms": 0,
                    "input_tokens": None,
                    "output_tokens": None,
                    "cost_usd": None,
                }  # fmt: skip
            )
            return trace.finish(
                outcome="cannot_complete",
                exit_reason="completed",
                reply=FALLBACK_MESSAGE,
                reason_code="INVALID_OUTPUT",
            )

        if isinstance(output, RespondInput):
            # Record the terminal call through the shared executor so both runners' traces match.
            executor.execute(RESPOND_TOOL_NAME, output.model_dump(exclude_none=True))
            outcome, reply = final_reply(output)
            if outcome != "out_of_scope":
                reply = checked.get("reply", reply)
            return trace.finish(
                outcome=outcome, exit_reason="completed", reply=reply, reason_code=output.reason_code
            )
        return trace.finish(
            outcome="cannot_complete",
            exit_reason="completed",
            reply=FALLBACK_MESSAGE,
            reason_code="EMPTY_REPLY",
        )
