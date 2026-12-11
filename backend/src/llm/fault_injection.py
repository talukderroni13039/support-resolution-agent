"""Fault injection for tests and evals: make an outside system fail on purpose.

A plan is a comma-separated list of `target:mode`, for example `carrier:timeout_once,policy_search:empty`.

Targets: carrier, policy_search, order_lookup, email.
Modes:
    timeout     every call times out            timeout_once   only the first call does
    down        every call is refused           down_once      only the first call is
    malformed   the system answers with data that does not fit the expected shape
    empty       the system answers with nothing
    error       the call raises an unexpected error

The plan in force comes from `use(...)` (tests, and one eval case at a time) or else from the `FAULTS`
environment variable. It is ignored when `APP_ENV=prod`.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar

TARGETS = ("carrier", "policy_search", "order_lookup", "email")
MODES = ("timeout", "down", "malformed", "empty", "error")


class FaultPlan:
    def __init__(self, spec: str | None = "") -> None:
        self.spec = (spec or "").strip()
        self._modes: dict[str, tuple[str, bool]] = {}
        self._calls: dict[str, int] = {}
        for part in filter(None, (p.strip() for p in self.spec.split(","))):
            target, _, mode = part.partition(":")
            once = mode.endswith("_once")
            mode = mode.removesuffix("_once")
            if target not in TARGETS or mode not in MODES:
                raise ValueError(
                    f"Bad fault '{part}'. Use target:mode with target in {TARGETS} and mode in {MODES} "
                    "(add _once to fail only the first call)."
                )
            self._modes[target] = (mode, once)

    def __bool__(self) -> bool:
        return bool(self._modes)

    def take(self, target: str) -> str | None:
        """The fault to apply to this call to `target`, if any. Counts the call."""
        self._calls[target] = self._calls.get(target, 0) + 1
        if target not in self._modes:
            return None
        mode, once = self._modes[target]
        if once and self._calls[target] > 1:
            return None
        return mode

    def calls(self, target: str) -> int:
        return self._calls.get(target, 0)


_current: ContextVar[FaultPlan | None] = ContextVar("fault_plan", default=None)
_from_env: FaultPlan | None = None


def current() -> FaultPlan:
    plan = _current.get()
    if plan is not None:
        return plan
    global _from_env
    if _from_env is None:
        from src.core.config import get_settings

        settings = get_settings()
        _from_env = FaultPlan("" if settings.app_env == "prod" else settings.faults)
    return _from_env


@contextmanager
def use(plan: FaultPlan | str | None) -> Iterator[FaultPlan]:
    """Apply a plan to everything called inside the block (this task or thread only)."""
    plan = plan if isinstance(plan, FaultPlan) else FaultPlan(plan)
    token = _current.set(plan)
    try:
        yield plan
    finally:
        _current.reset(token)
