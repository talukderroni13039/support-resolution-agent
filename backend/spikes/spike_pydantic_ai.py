"""Framework spike 1: Pydantic AI. The loop plus one real tool, checked against the five needs in
spec section 13.1. Throwaway code: kept only as the evidence behind the DECISIONS.md entry.

Run from `backend/` (isolated environment, the project venv is not touched):

    uv run --no-project --python 3.12 --with "pydantic-ai-slim[anthropic]" --with sqlalchemy \
        --with python-dotenv python spikes/spike_pydantic_ai.py
"""

from __future__ import annotations

import asyncio
import importlib.metadata as md
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

t_import = time.perf_counter()
from pydantic_ai import (  # noqa: E402
    Agent,
    DeferredToolRequests,
    DeferredToolResults,
    ModelMessagesTypeAdapter,
    ModelResponse,
    Tool,
    ToolOutput,
)
from pydantic_ai.models.anthropic import AnthropicModel, AnthropicModelSettings  # noqa: E402
from pydantic_ai.providers.anthropic import AnthropicProvider  # noqa: E402

IMPORT_MS = int((time.perf_counter() - t_import) * 1000)

from sqlalchemy.orm import Session  # noqa: E402

from src.core.clock import FixedClock  # noqa: E402
from src.core.config import get_settings  # noqa: E402
from src.core.database import create_all, make_engine  # noqa: E402
from src.domains.agent.runner import RunContext  # noqa: E402
from src.domains.agent.tool_executor import ToolExecutor  # noqa: E402
from src.domains.agent.tool_registry import build_registry  # noqa: E402
from src.domains.agent.tools.respond import RespondInput  # noqa: E402
from src.domains.agent.trace import TraceRecorder  # noqa: E402
from src.domains.chat.prompts import build_system_prompt  # noqa: E402
from src.llm.cost_tracker import UsageLedger  # noqa: E402
from src.seeding import seed_database  # noqa: E402

RESULTS = Path(__file__).parent / "results" / "pydantic_ai.json"
settings = get_settings()
ledger = UsageLedger()


def make_context() -> RunContext:
    engine = make_engine("sqlite://")
    create_all(engine)
    db = Session(engine)
    clock = FixedClock("2026-12-04T12:00:00Z")
    seed_database(db, clock)
    return RunContext(
        customer_id="cus_omar", customer_name="Omar Reyes", message="", db=db, clock=clock, settings=settings
    )


def steps_from(messages: list) -> list[dict]:
    """Need 2: every model call with its own tokens and latency."""
    steps = []
    for message in messages:
        if isinstance(message, ModelResponse):
            ledger.record(
                model=settings.llm_model,
                source="spike:pydantic_ai",
                input_tokens=message.usage.input_tokens,
                output_tokens=message.usage.output_tokens,
            )
            steps.append(
                {
                    "type": "model_call",
                    "input_tokens": message.usage.input_tokens,
                    "output_tokens": message.usage.output_tokens,
                    "duration_s": getattr(message, "duration", None) and message.duration.total_seconds(),
                    "finish_reason": message.finish_reason,
                    "parts": [type(p).__name__ for p in message.parts],
                }
            )
    return steps


async def loop_with_one_tool(model: AnthropicModel) -> dict:
    """Needs 1, 2, 4: our Pydantic schema and executor behind a framework tool, on claude-haiku-5-5."""
    ctx = make_context()
    registry = build_registry()
    trace = TraceRecorder("spike", settings.llm_model)
    executor = ToolExecutor(registry, ctx, trace)
    spec = registry.get("get_order")

    def get_order(**kwargs: object) -> dict:
        return executor.execute("get_order", kwargs).output

    agent = Agent(
        model,
        instructions=build_system_prompt(ctx.customer_name, ctx.clock.now().date(), settings),
        tools=[Tool.from_schema(get_order, name=spec.name, description=spec.description, json_schema=spec.input_schema())],
        output_type=ToolOutput(RespondInput, name="respond", description="Send the final reply to the customer."),
    )
    started = time.perf_counter()
    nodes = []
    async with agent.iter("Where is my order 1120?") as run:
        async for node in run:
            nodes.append(type(node).__name__)
    result = run.result
    return {
        "output_type": type(result.output).__name__,
        "outcome": result.output.outcome,
        "reply": result.output.message,
        "graph_nodes": nodes,
        "model_steps": steps_from(result.all_messages()),
        "our_executor_trace": [{"name": s["name"], "status": s["status"]} for s in trace.steps],
        "wall_ms": int((time.perf_counter() - started) * 1000),
        "run_usage": {"requests": result.usage.requests, "input": result.usage.input_tokens, "output": result.usage.output_tokens},
    }


async def pause_for_confirmation(model: AnthropicModel) -> dict:
    """Need 3: hold a write tool until someone approves, with the pause surviving serialisation."""
    executed: list[dict] = []

    def start_return(order_number: str, reason: str) -> dict:
        executed.append({"order_number": order_number, "reason": reason})
        return {"status": "return_started", "order_number": order_number}

    agent = Agent(
        model,
        instructions="You are a support assistant. To start a return, call start_return.",
        tools=[Tool(start_return, requires_approval=True)],
        output_type=[str, DeferredToolRequests],
    )
    first = await agent.run("Start a return for order 1015, the shoes are unworn.")
    paused = isinstance(first.output, DeferredToolRequests)
    out: dict = {"paused": paused, "executed_before_approval": len(executed), "steps_1": steps_from(first.all_messages())}
    if not paused:
        return out

    call = first.output.approvals[0]
    out["pending_call"] = {"tool": call.tool_name, "args": call.args_as_dict()}
    # Serialise the paused conversation the way a web request boundary would, then resume from JSON.
    stored = first.all_messages_json()
    restored = ModelMessagesTypeAdapter.validate_json(stored)
    second = await agent.run(
        message_history=restored, deferred_tool_results=DeferredToolResults(approvals={call.tool_call_id: True})
    )
    out.update(
        {
            "stored_bytes": len(stored),
            "executed_after_approval": len(executed),
            "final_text": second.output if isinstance(second.output, str) else type(second.output).__name__,
            "steps_2": steps_from(second.new_messages()),
        }
    )
    return out


async def main() -> None:
    model = AnthropicModel(
        settings.llm_model,
        provider=AnthropicProvider(api_key=settings.anthropic_api_key),
        settings=AnthropicModelSettings(max_tokens=settings.llm_max_tokens, anthropic_effort=settings.llm_effort),
    )
    report: dict = {
        "framework": "pydantic-ai-slim",
        "version": md.version("pydantic-ai-slim"),
        "anthropic_sdk": md.version("anthropic"),
        "model": settings.llm_model,
        "packages_in_env": len(list(md.distributions())),
        "import_ms": IMPORT_MS,
    }
    for name, probe in (("loop_with_one_tool", loop_with_one_tool), ("pause_for_confirmation", pause_for_confirmation)):
        try:
            report[name] = await probe(model)
        except Exception as exc:  # noqa: BLE001 - a spike records what broke
            report[name] = {"error": f"{type(exc).__name__}: {exc}"[:800]}
    RESULTS.write_text(json.dumps(report, indent=2, default=str), encoding="utf-8")
    print(json.dumps(report, indent=2, default=str))


if __name__ == "__main__":
    asyncio.run(main())
