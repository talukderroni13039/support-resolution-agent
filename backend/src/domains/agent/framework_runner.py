"""The same agent loop on Pydantic AI (chosen in the Week 1 spikes; see DECISIONS.md).

The framework owns the loop: calling the model, dispatching tool calls, validating the typed
`respond` output, and counting requests. Everything else is shared with `RawLoopRunner`: the tool
registry and executor, the system prompt, the trace format, and the fixed wording.
"""

from __future__ import annotations

import os
from typing import Any

os.environ.setdefault("PYDANTIC_AI_NO_BANNER", "1")  # keep CLI and eval output clean

from anthropic import AsyncAnthropic  # noqa: E402
from pydantic_ai import (  # noqa: E402
    Agent,
    CallToolsNode,
    ModelAPIError,
    ModelRequest,
    ModelResponse,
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
from pydantic_ai.providers.anthropic import AnthropicProvider  # noqa: E402

from src.core.config import Settings  # noqa: E402
from src.domains.agent.raw_loop_runner import final_reply  # noqa: E402
from src.domains.agent.runner import AgentRun, RunContext  # noqa: E402
from src.domains.agent.tool_executor import ToolExecutor  # noqa: E402
from src.domains.agent.tool_registry import ToolRegistry, ToolSpec, build_registry  # noqa: E402
from src.domains.agent.tools.respond import RESPOND_TOOL_NAME, RespondInput  # noqa: E402
from src.domains.agent.trace import TraceRecorder  # noqa: E402
from src.domains.chat.prompts import build_system_prompt  # noqa: E402
from src.domains.chat.standard_responses import FALLBACK_MESSAGE  # noqa: E402
from src.llm.budget_guard import BudgetGuard, LLMError  # noqa: E402
from src.llm.chat_model import require_api_key  # noqa: E402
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
            self._client = AsyncAnthropic(
                api_key=require_api_key(settings),
                timeout=settings.llm_timeout_seconds,
                max_retries=settings.llm_max_retries,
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
        executor = ToolExecutor(self.registry, context, trace)
        respond_spec = self.registry.get(RESPOND_TOOL_NAME)
        agent: Agent[None, RespondInput | str] = Agent(
            self._model,
            instructions=build_system_prompt(
                context.customer_name, context.clock.now().date(), context.settings
            ),
            tools=[self._tool(spec, executor) for spec in self.registry.all() if not spec.is_terminal],
            # The typed terminal tool. Plain text is also accepted, as in the raw loop.
            output_type=[
                ToolOutput(
                    RespondInput,
                    name=RESPOND_TOOL_NAME,
                    description=respond_spec.description if respond_spec else None,
                ),
                str,
            ],
        )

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
            async with agent.iter(
                context.message,
                message_history=history_to_model_messages(context.history),
                usage_limits=UsageLimits(request_limit=context.settings.run_max_steps),
            ) as run:
                async for node in run:
                    # A CallToolsNode carries the model response that was just received; record it
                    # before the node runs its tools, so trace steps stay in execution order.
                    if isinstance(node, CallToolsNode):
                        self._record_model_call(trace, node.model_response)
            output = run.result.output if run.result else None
        except UsageLimitExceeded:
            return trace.finish(
                outcome=None, exit_reason="max_steps", reply=FALLBACK_MESSAGE, reason_code="MAX_STEPS"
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
            return trace.finish(
                outcome=outcome, exit_reason="completed", reply=reply, reason_code=output.reason_code
            )
        if isinstance(output, str) and output.strip():
            return trace.finish(
                outcome="answered",
                exit_reason="completed",
                reply=output.strip(),
                reason_code="NO_RESPOND_CALL",
            )
        return trace.finish(
            outcome="cannot_complete",
            exit_reason="completed",
            reply=FALLBACK_MESSAGE,
            reason_code="EMPTY_REPLY",
        )
