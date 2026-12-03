"""FastAPI dependencies. Tests override these to inject a fixed clock and a scripted runner."""

from __future__ import annotations

from fastapi import Request

from src.core.clock import Clock, SystemClock
from src.core.config import Settings, get_settings
from src.core.exceptions import llm_error
from src.domains.agent.factory import build_runner
from src.domains.agent.runner import AgentRunner
from src.llm.budget_guard import LLMError


def get_clock() -> Clock:
    return SystemClock()


def get_app_settings() -> Settings:
    return get_settings()


def get_runner(request: Request) -> AgentRunner:
    """The configured runner, built once per process."""
    runner = getattr(request.app.state, "runner", None)
    if runner is None:
        settings = get_settings()
        try:
            runner = build_runner(settings, source=f"api:{settings.agent_runner}")
        except LLMError as exc:
            raise llm_error(exc.code, exc.message) from exc
        request.app.state.runner = runner
    return runner
