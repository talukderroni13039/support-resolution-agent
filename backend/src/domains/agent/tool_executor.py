"""Runs one tool call: look up, validate the arguments, run the handler, and record the trace step.

The model proposes a call; this code decides whether and how it runs. Both runners go through here,
so validation, ownership checks, and tracing are identical for the raw loop and the framework.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass

from pydantic import BaseModel, ValidationError

from src.domains.agent.agent_state import RunGuard
from src.domains.agent.runner import RunContext
from src.domains.agent.tool_registry import ToolError, ToolRegistry
from src.domains.agent.trace import TraceRecorder

logger = logging.getLogger(__name__)


@dataclass
class ToolResult:
    name: str
    output: dict
    ok: bool
    args: BaseModel | None = None  # validated arguments, set when validation passed


def _validation_hint(exc: ValidationError) -> str:
    parts = []
    for err in exc.errors()[:4]:
        location = ".".join(str(p) for p in err["loc"]) or "input"
        parts.append(f"{location}: {err['msg']}")
    return "Fix the arguments and call the tool again. " + "; ".join(parts)


class ToolExecutor:
    def __init__(
        self,
        registry: ToolRegistry,
        context: RunContext,
        trace: TraceRecorder,
        guard: RunGuard | None = None,
    ) -> None:
        self.registry = registry
        self.context = context
        self.trace = trace
        self.guard = guard

    def execute(self, name: str, raw_input: dict | None) -> ToolResult:
        """Raises `RunStopped` when the run guard sees a loop or too many errors in a row."""
        started = time.perf_counter()
        raw_input = raw_input if isinstance(raw_input, dict) else {}
        args: BaseModel | None = None
        spec = self.registry.get(name)
        counted = self.guard is not None and not (spec and spec.is_terminal)
        if counted:
            self.guard.before_tool_call(name, raw_input)  # loop detection: nothing runs the third time
        self.context.last_call_attempts = None

        if spec is None:
            output = {
                "error": "UNKNOWN_TOOL",
                "hint": f"No tool named '{name}'. Available tools: {', '.join(self.registry.names())}.",
            }
        else:
            try:
                args = spec.input_model.model_validate(raw_input)
                output = spec.handler(self.context, args)
            except ValidationError as exc:
                args = None
                output = {"error": "INVALID_ARGUMENTS", "hint": _validation_hint(exc)}
            except ToolError as exc:
                output = {"error": exc.code, "hint": exc.hint}
            except Exception:  # noqa: BLE001 - the model gets an actionable error, the log gets the stack
                logger.exception("Tool %s failed", name)
                output = {
                    "error": "TOOL_FAILED",
                    "hint": "This lookup failed unexpectedly. Try once more; if it fails again, tell the "
                    "customer you could not complete the request.",
                }

        ok = "error" not in output
        self.trace.add_tool_call(
            name=name,
            tool_input=raw_input,
            output=output,
            status="ok" if ok else "error",
            error=None if ok else output["error"],
            latency_ms=int((time.perf_counter() - started) * 1000),
            attempts=self.context.last_call_attempts,
        )
        if counted:
            self.guard.after_tool_call(ok)
        return ToolResult(name=name, output=output, ok=ok, args=args if ok else None)
