"""Step-by-step trace of one run (spec section 9). Both runners record through this class."""

from __future__ import annotations

import json
import time

from src.core.database import new_id
from src.domains.agent.runner import AgentRun


class TraceRecorder:
    def __init__(self, runner: str, model: str) -> None:
        self.run_id = new_id("run")
        self.runner = runner
        self.model = model
        self.steps: list[dict] = []
        self._started = time.perf_counter()
        self.llm_calls = 0
        self.input_tokens = 0
        self.output_tokens = 0
        self.cost_usd = 0.0
        self.validation: dict | None = None  # the output validator's final verdict

    def add_model_call(
        self,
        *,
        text: str,
        tool_calls: list[dict],
        stop_reason: str | None,
        input_tokens: int,
        output_tokens: int,
        cost_usd: float,
        latency_ms: int | None,
        status: str = "ok",
        error: str | None = None,
    ) -> None:
        self.llm_calls += 1
        self.input_tokens += input_tokens
        self.output_tokens += output_tokens
        self.cost_usd += cost_usd
        self.steps.append(
            {
                "step": len(self.steps) + 1,
                "type": "model_call",
                "name": self.model,
                "input": None,
                "output": {"text": text, "tool_calls": tool_calls, "stop_reason": stop_reason},
                "status": status,
                "error": error,
                "latency_ms": latency_ms,
                "input_tokens": input_tokens,
                "output_tokens": output_tokens,
                "cost_usd": round(cost_usd, 6),
            }
        )

    def add_tool_call(
        self,
        *,
        name: str,
        tool_input: dict,
        output: dict,
        status: str,
        error: str | None,
        latency_ms: int,
        attempts: int | None = None,
    ) -> None:
        step = {
            "step": len(self.steps) + 1,
            "type": "tool_call",
            "name": name,
            "input": tool_input,
            "output": output,
            "status": status,
            "error": error,
            "latency_ms": latency_ms,
            "input_tokens": None,
            "output_tokens": None,
            "cost_usd": None,
        }
        if attempts and attempts > 1:
            step["attempts"] = attempts  # the outside call was retried
        self.steps.append(step)

    def add_guard(
        self,
        name: str,
        *,
        detail: dict,
        status: str = "ok",
        error: str | None = None,
        latency_ms: int = 0,
    ) -> None:
        """A decision made by harness code, not by the model: a retry, a compaction, a validation
        verdict, or a limit that stopped the run."""
        self.steps.append(
            {
                "step": len(self.steps) + 1,
                "type": "guard",
                "name": name,
                "input": None,
                "output": detail,
                "status": status,
                "error": error,
                "latency_ms": latency_ms,
                "input_tokens": None,
                "output_tokens": None,
                "cost_usd": None,
            }
        )

    def add_analysis(
        self,
        output: dict,
        *,
        model: str,
        status: str,
        error: str | None,
        input_tokens: int,
        output_tokens: int,
        cost_usd: float,
        latency_ms: int,
    ) -> None:
        """The query-analysis call that runs before the agent: a model call, so it is counted."""
        self.llm_calls += 1
        self.input_tokens += input_tokens
        self.output_tokens += output_tokens
        self.cost_usd += cost_usd
        self.steps.append(
            {
                "step": len(self.steps) + 1,
                "type": "analysis",
                "name": "query_analysis",
                "input": {"model": model},
                "output": output,
                "status": status,
                "error": error,
                "latency_ms": latency_ms,
                "input_tokens": input_tokens,
                "output_tokens": output_tokens,
                "cost_usd": round(cost_usd, 6),
            }
        )

    def last_input_tokens(self) -> int:
        for step in reversed(self.steps):
            if step["type"] == "model_call" and step["status"] == "ok":
                return step["input_tokens"] or 0
        return 0

    def tool_outputs(self) -> list[dict]:
        """Successful tool results of this run, for output validation."""
        return [
            {"name": s["name"], "input": s["input"], "output": s["output"]}
            for s in self.steps
            if s["type"] == "tool_call" and s["status"] == "ok" and s["name"] != "respond"
        ]

    def stop(self, stopped: Exception, reply: str) -> AgentRun:
        """End the run because a limit was hit (`RunStopped`). The step says which one."""
        exit_reason = getattr(stopped, "exit_reason", "stopped")
        self.add_guard(
            "run_stopped",
            detail={"exit_reason": exit_reason, "detail": getattr(stopped, "detail", "")},
            status="error",
            error=exit_reason,
        )
        return self.finish(
            outcome=None, exit_reason=exit_reason, reply=reply, reason_code=exit_reason.upper()
        )

    def finish(
        self, *, outcome: str | None, exit_reason: str, reply: str, reason_code: str | None = None
    ) -> AgentRun:
        return AgentRun(
            run_id=self.run_id,
            runner=self.runner,
            model=self.model,
            status="completed" if exit_reason == "completed" else "stopped",
            outcome=outcome,
            exit_reason=exit_reason,
            reply=reply,
            reason_code=reason_code,
            steps=self.steps,
            llm_calls=self.llm_calls,
            input_tokens=self.input_tokens,
            output_tokens=self.output_tokens,
            cost_usd=round(self.cost_usd, 6),
            latency_ms=int((time.perf_counter() - self._started) * 1000),
            validation=self.validation,
        )


def format_trace(run: dict) -> str:
    """Human-readable trace for the CLI. Takes a stored run (`chat_service.run_to_dict`)."""
    usage = run["usage"]
    lines = [f"run {run['run_id']}  runner={run['runner']}  model={run['model']}"]
    for step in run["steps"]:
        head = f"  [{step['step']}] {step['type']:<10} {step['name']}"
        if step["type"] == "model_call":
            out = step["output"]
            calls = ", ".join(c["name"] for c in out["tool_calls"]) or "-"
            lines.append(
                f"{head}  tokens in/out={step['input_tokens']}/{step['output_tokens']}  "
                f"cost=${step['cost_usd']:.6f}  {step['latency_ms']}ms  stop={out['stop_reason']}  "
                f"tools: {calls}"
            )
            if out["text"]:
                lines.append(f"        text: {out['text'][:300]}")
        elif step["type"] == "analysis":
            lines.append(
                f"{head}  tokens in/out={step['input_tokens']}/{step['output_tokens']}  "
                f"cost=${step['cost_usd'] or 0:.6f}  {step['latency_ms']}ms  {step['status']}"
            )
            lines.append(f"        output: {json.dumps(step['output'], ensure_ascii=False)[:600]}")
        elif step["type"] == "guard":
            lines.append(f"{head}  {step['status']}  {json.dumps(step['output'], ensure_ascii=False)[:400]}")
        else:
            retried = f"  attempts={step['attempts']}" if step.get("attempts") else ""
            lines.append(f"{head}  {step['status']}  {step['latency_ms']}ms{retried}")
            lines.append(f"        input:  {json.dumps(step['input'], ensure_ascii=False)}")
            lines.append(f"        output: {json.dumps(step['output'], ensure_ascii=False)[:600]}")
    lines.append(
        f"  outcome={run['outcome']}  exit={run['exit_reason']}  llm_calls={usage['llm_calls']}  "
        f"tokens in/out={usage['input_tokens']}/{usage['output_tokens']}  cost=${usage['cost_usd']:.6f}  "
        f"{usage['latency_ms']}ms"
    )
    return "\n".join(lines)
