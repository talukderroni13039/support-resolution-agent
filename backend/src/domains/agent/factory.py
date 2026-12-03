"""Selects the runner: `AGENT_RUNNER=raw|framework`."""

from __future__ import annotations

from src.core.config import Settings
from src.domains.agent.runner import AgentRunner

RUNNER_NAMES = ("raw", "framework")


def build_runner(settings: Settings, name: str | None = None, source: str | None = None) -> AgentRunner:
    """`source` labels the calls in the usage ledger (for example `eval:raw`)."""
    name = name or settings.agent_runner
    if name == "raw":
        from src.domains.agent.raw_loop_runner import RawLoopRunner
        from src.llm.chat_model import AnthropicChatModel

        return RawLoopRunner(AnthropicChatModel(settings, source=source or "raw"))
    if name == "framework":
        from src.domains.agent.framework_runner import FrameworkRunner

        return FrameworkRunner(settings, source=source or "framework")
    raise ValueError(f"Unknown AGENT_RUNNER '{name}'. Use one of: {', '.join(RUNNER_NAMES)}.")
