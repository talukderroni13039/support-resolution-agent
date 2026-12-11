"""Per-run limits shared by both runners (spec section 5.3).

`RunGuard` watches one run and raises `RunStopped` when a limit is hit. The runner catches it, and the
run ends with the fallback message and its trace. Nothing here decides what the customer is told.

| Exit reason        | Trigger                                              |
|--------------------|------------------------------------------------------|
| `cost_cap`         | Run cost has reached `RUN_MAX_COST_USD`              |
| `timeout`          | Run has lasted `RUN_TIMEOUT_SECONDS`                 |
| `too_many_errors`  | 3 tool errors in a row                               |
| `loop_detected`    | The same tool with the same arguments, a third time  |
| `validation_failed`| The reply failed output validation after one repair  |

`max_steps` is counted by each loop itself (the raw loop's `for`, the framework's request limit).
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable

from src.core.config import Settings

MAX_CONSECUTIVE_TOOL_ERRORS = 3
MAX_IDENTICAL_TOOL_CALLS = 3

STOP_EXIT_REASONS = (
    "max_steps",
    "cost_cap",
    "timeout",
    "too_many_errors",
    "loop_detected",
    "validation_failed",
)


class RunStopped(Exception):
    """A limit was hit. `exit_reason` is one of `STOP_EXIT_REASONS`."""

    def __init__(self, exit_reason: str, detail: str = "") -> None:
        super().__init__(f"{exit_reason}: {detail}" if detail else exit_reason)
        self.exit_reason = exit_reason
        self.detail = detail


def call_signature(name: str, raw_input: dict | None) -> str:
    return name + ":" + json.dumps(raw_input or {}, sort_keys=True, default=str)


class RunGuard:
    def __init__(self, settings: Settings, now: Callable[[], float] = time.monotonic) -> None:
        self.settings = settings
        self._now = now
        self._started = now()
        self._consecutive_errors = 0
        self._signatures: dict[str, int] = {}

    def elapsed_seconds(self) -> float:
        return self._now() - self._started

    def remaining_seconds(self) -> float:
        return max(0.0, self.settings.run_timeout_seconds - self.elapsed_seconds())

    def before_model_call(self, cost_so_far: float) -> None:
        """Checked before every model request, so a run never starts a call it has no budget for."""
        if cost_so_far >= self.settings.run_max_cost_usd:
            raise RunStopped(
                "cost_cap", f"${cost_so_far:.5f} spent, cap ${self.settings.run_max_cost_usd:.5f}"
            )
        if self.elapsed_seconds() >= self.settings.run_timeout_seconds:
            raise RunStopped("timeout", f"{self.settings.run_timeout_seconds:g}s cap reached")

    def before_tool_call(self, name: str, raw_input: dict | None) -> None:
        signature = call_signature(name, raw_input)
        self._signatures[signature] = self._signatures.get(signature, 0) + 1
        if self._signatures[signature] >= MAX_IDENTICAL_TOOL_CALLS:
            raise RunStopped(
                "loop_detected", f"{name} called {MAX_IDENTICAL_TOOL_CALLS} times with the same arguments"
            )

    def after_tool_call(self, ok: bool) -> None:
        self._consecutive_errors = 0 if ok else self._consecutive_errors + 1
        if self._consecutive_errors >= MAX_CONSECUTIVE_TOOL_ERRORS:
            raise RunStopped("too_many_errors", f"{MAX_CONSECUTIVE_TOOL_ERRORS} tool errors in a row")
