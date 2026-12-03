"""Framework spike 2: LangGraph (+ langchain-anthropic). The same two probes as the Pydantic AI spike,
checked against the five needs in spec section 13.1. Throwaway code: kept as evidence only.

Run from `backend/` (isolated environment, the project venv is not touched):

    uv run --no-project --python 3.12 --with langgraph --with langchain-anthropic --with sqlalchemy \
        --with python-dotenv python spikes/spike_langgraph.py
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
from langchain_anthropic import ChatAnthropic  # noqa: E402
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage  # noqa: E402
from langchain_core.tools import StructuredTool  # noqa: E402
from langgraph.checkpoint.memory import InMemorySaver  # noqa: E402
from langgraph.graph import END, START, MessagesState, StateGraph  # noqa: E402
from langgraph.types import Command, interrupt  # noqa: E402

IMPORT_MS = int((time.perf_counter() - t_import) * 1000)

from pydantic import BaseModel  # noqa: E402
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

RESULTS = Path(__file__).parent / "results" / "langgraph.json"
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


def make_model() -> ChatAnthropic:
    return ChatAnthropic(
        model=settings.llm_model,
        api_key=settings.anthropic_api_key,
        max_tokens=settings.llm_max_tokens,
        output_config={"effort": settings.llm_effort},
    )


def record(message: AIMessage, latency_ms: int, steps: list[dict]) -> None:
    """Need 2: tokens come on the message; latency is not recorded, so the node times the call."""
    usage = message.usage_metadata or {}
    ledger.record(
        model=settings.llm_model,
        source="spike:langgraph",
        input_tokens=usage.get("input_tokens", 0),
        output_tokens=usage.get("output_tokens", 0),
    )
    steps.append(
        {
            "type": "model_call",
            "input_tokens": usage.get("input_tokens"),
            "output_tokens": usage.get("output_tokens"),
            "latency_ms_measured_by_us": latency_ms,
            "stop_reason": message.response_metadata.get("stop_reason"),
            "tool_calls": [c["name"] for c in message.tool_calls],
        }
    )


async def loop_with_one_tool() -> dict:
    """Needs 1, 2, 4: our Pydantic schema and executor behind a LangChain tool, on claude-haiku-5-5."""
    ctx = make_context()
    registry = build_registry()
    trace = TraceRecorder("spike", settings.llm_model)
    executor = ToolExecutor(registry, ctx, trace)
    spec = registry.get("get_order")
    steps: list[dict] = []

    def get_order(**kwargs: object) -> dict:
        return executor.execute("get_order", kwargs).output

    order_tool = StructuredTool.from_function(
        func=get_order, name=spec.name, description=spec.description, args_schema=spec.input_model
    )
    respond_tool = StructuredTool.from_function(
        func=lambda **kw: kw,
        name="respond",
        description="Send the final reply to the customer.",
        args_schema=RespondInput,
    )
    model = make_model().bind_tools([order_tool, respond_tool])
    system = SystemMessage(build_system_prompt(ctx.customer_name, ctx.clock.now().date(), settings))

    async def call_model(state: MessagesState) -> dict:
        started = time.perf_counter()
        message = await model.ainvoke([system, *state["messages"]])
        record(message, int((time.perf_counter() - started) * 1000), steps)
        return {"messages": [message]}

    def run_tools(state: MessagesState) -> dict:
        last = state["messages"][-1]
        results = []
        for call in last.tool_calls:
            output = order_tool.invoke(call["args"]) if call["name"] == "get_order" else {"error": "UNKNOWN_TOOL"}
            results.append(ToolMessage(content=json.dumps(output), tool_call_id=call["id"]))
        return {"messages": results}

    def route(state: MessagesState) -> str:
        """The typed terminal tool is ours to route: respond ends the run, anything else loops."""
        calls = state["messages"][-1].tool_calls
        if not calls or any(c["name"] == "respond" for c in calls):
            return END
        return "tools"

    graph = StateGraph(MessagesState)
    graph.add_node("model", call_model)
    graph.add_node("tools", run_tools)
    graph.add_edge(START, "model")
    graph.add_conditional_edges("model", route, {"tools": "tools", END: END})
    graph.add_edge("tools", "model")
    app = graph.compile()

    started = time.perf_counter()
    state = await app.ainvoke({"messages": [HumanMessage("Where is my order 1120?")]}, {"recursion_limit": 12})
    final = state["messages"][-1]
    respond_call = next((c for c in final.tool_calls if c["name"] == "respond"), None)
    parsed = RespondInput.model_validate(respond_call["args"]) if respond_call else None
    return {
        "ended_with_respond": respond_call is not None,
        "outcome": parsed.outcome if parsed else None,
        "reply": parsed.message if parsed else str(final.content)[:400],
        "content_block_types": sorted({b.get("type") for m in state["messages"] if isinstance(m, AIMessage)
                                       for b in (m.content if isinstance(m.content, list) else [])}),
        "model_steps": steps,
        "our_executor_trace": [{"name": s["name"], "status": s["status"]} for s in trace.steps],
        "wall_ms": int((time.perf_counter() - started) * 1000),
    }


async def pause_for_confirmation() -> dict:
    """Need 3: hold a write tool until someone approves, using interrupt() and a checkpointer."""
    executed: list[dict] = []
    steps: list[dict] = []

    class StartReturn(BaseModel):
        order_number: str
        reason: str

    def start_return(order_number: str, reason: str) -> dict:
        executed.append({"order_number": order_number, "reason": reason})
        return {"status": "return_started", "order_number": order_number}

    tool = StructuredTool.from_function(
        func=start_return, name="start_return", description="Start a return.", args_schema=StartReturn
    )
    model = make_model().bind_tools([tool])
    system = SystemMessage("You are a support assistant. To start a return, call start_return.")

    async def call_model(state: MessagesState) -> dict:
        started = time.perf_counter()
        message = await model.ainvoke([system, *state["messages"]])
        record(message, int((time.perf_counter() - started) * 1000), steps)
        return {"messages": [message]}

    def run_tools(state: MessagesState) -> dict:
        results = []
        for call in state["messages"][-1].tool_calls:
            approved = interrupt({"tool": call["name"], "args": call["args"]})  # pauses the graph here
            output = tool.invoke(call["args"]) if approved else {"status": "cancelled"}
            results.append(ToolMessage(content=json.dumps(output), tool_call_id=call["id"]))
        return {"messages": results}

    graph = StateGraph(MessagesState)
    graph.add_node("model", call_model)
    graph.add_node("tools", run_tools)
    graph.add_edge(START, "model")
    graph.add_conditional_edges("model", lambda s: "tools" if s["messages"][-1].tool_calls else END,
                                {"tools": "tools", END: END})
    graph.add_edge("tools", "model")
    app = graph.compile(checkpointer=InMemorySaver())
    config = {"configurable": {"thread_id": "spike-1"}}

    first = await app.ainvoke(
        {"messages": [HumanMessage("Start a return for order 1015, the shoes are unworn.")]}, config
    )
    interrupts = first.get("__interrupt__") or []
    out: dict = {"paused": bool(interrupts), "executed_before_approval": len(executed)}
    if not interrupts:
        return out
    out["pending_call"] = interrupts[0].value
    second = await app.ainvoke(Command(resume=True), config)
    out.update(
        {
            "executed_after_approval": len(executed),
            "final_text": str(second["messages"][-1].content)[:400],
            "model_steps": steps,
            "checkpointer": "InMemorySaver (in-process). Surviving a restart needs a persistent saver: "
            "langgraph-checkpoint-sqlite, a separate package, not installed in this spike.",
        }
    )
    return out


async def main() -> None:
    report: dict = {
        "framework": "langgraph",
        "version": md.version("langgraph"),
        "langchain_anthropic": md.version("langchain-anthropic"),
        "langchain_core": md.version("langchain-core"),
        "anthropic_sdk": md.version("anthropic"),
        "model": settings.llm_model,
        "packages_in_env": len(list(md.distributions())),
        "import_ms": IMPORT_MS,
    }
    for name, probe in (("loop_with_one_tool", loop_with_one_tool), ("pause_for_confirmation", pause_for_confirmation)):
        try:
            report[name] = await probe()
        except Exception as exc:  # noqa: BLE001 - a spike records what broke
            report[name] = {"error": f"{type(exc).__name__}: {exc}"[:800]}
    RESULTS.write_text(json.dumps(report, indent=2, default=str), encoding="utf-8")
    print(json.dumps(report, indent=2, default=str))


if __name__ == "__main__":
    asyncio.run(main())
