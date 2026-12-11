"""Scripted models for tests: they replay fixed turns, so no test makes an API call."""

from __future__ import annotations

import copy

from pydantic_ai import ModelHTTPError, ModelResponse, TextPart, ToolCallPart
from pydantic_ai.models.function import AgentInfo, FunctionModel

from src.domains.chat.services.query_analysis import AnalysisResult, QueryAnalysis, tidy
from src.llm.budget_guard import LLMError
from src.llm.chat_model import ModelTurn, ToolCall


def call(name: str, **tool_input: object) -> tuple[str, dict]:
    return name, tool_input


def respond(outcome: str, message: str, reason_code: str | None = None) -> tuple[str, dict]:
    args: dict = {"outcome": outcome, "message": message}
    if reason_code:
        args["reason_code"] = reason_code
    return "respond", args


class ScriptedChatModel:
    """For RawLoopRunner. Each script entry is one model turn: a list of tool calls, a text string,
    or an LLMError to raise. When the script runs out the last entry repeats."""

    model = "scripted-model"

    def __init__(self, script: list) -> None:
        self.script = script
        self.requests: list[dict] = []

    async def complete(self, *, system: str, messages: list[dict], tools: list[dict]) -> ModelTurn:
        self.requests.append({"system": system, "messages": copy.deepcopy(messages), "tools": tools})
        entry = self.script[min(len(self.requests) - 1, len(self.script) - 1)]
        if isinstance(entry, LLMError):
            raise entry
        if isinstance(entry, str):
            return ModelTurn(text=entry, tool_calls=[], content=[{"type": "text", "text": entry}],
                             stop_reason="end_turn", input_tokens=100, output_tokens=20, cost_usd=0.00002,
                             latency_ms=5)  # fmt: skip
        turn = len(self.requests)
        calls = [
            ToolCall(id=f"toolu_{turn}_{i}", name=name, input=args) for i, (name, args) in enumerate(entry)
        ]
        content = [{"type": "tool_use", "id": c.id, "name": c.name, "input": c.input} for c in calls]
        return ModelTurn(text="", tool_calls=calls, content=content, stop_reason="tool_use", input_tokens=100,
                         output_tokens=20, cost_usd=0.00002, latency_ms=5)  # fmt: skip


def scripted_function_model(script: list) -> FunctionModel:
    """For FrameworkRunner: the same script format, replayed through Pydantic AI's FunctionModel."""
    state = {"turn": 0}

    def reply(messages: list, info: AgentInfo) -> ModelResponse:
        entry = script[min(state["turn"], len(script) - 1)]
        state["turn"] += 1
        if isinstance(entry, LLMError):
            raise ModelHTTPError(status_code=503 if entry.retryable else 400, model_name="scripted-model")
        if isinstance(entry, str):
            return ModelResponse(parts=[TextPart(content=entry)])
        return ModelResponse(parts=[ToolCallPart(tool_name=name, args=args) for name, args in entry])

    return FunctionModel(reply, model_name="scripted-model")


def analysis(intent: str, standalone: str = "", **fields: object) -> QueryAnalysis:
    return QueryAnalysis(
        standalone_query=standalone,
        intent=intent,
        in_scope=fields.pop("in_scope", intent != "out_of_scope"),
        order_number=fields.pop("order_number", None),
        direct_reply=fields.pop("direct_reply", None),
        reason="scripted",
    )


class ScriptedAnalyzer:
    """Replays fixed analyses; an entry that is a string is an analysis failure with that error."""

    def __init__(self, script: list) -> None:
        self.script = script
        self.requests: list[dict] = []

    async def analyze(self, history: list[dict], message: str, pending_summary: str | None) -> AnalysisResult:
        self.requests.append({"history": history, "message": message, "pending": pending_summary})
        entry = self.script[min(len(self.requests) - 1, len(self.script) - 1)]
        if isinstance(entry, str):
            return AnalysisResult(None, "error", error=entry, model="scripted-analyzer", latency_ms=3)
        return AnalysisResult(
            tidy(entry, message), "ok", model="scripted-analyzer", input_tokens=50, output_tokens=10,
            cost_usd=0.00001, latency_ms=3,
        )  # fmt: skip

    async def aclose(self) -> None:
        return None
