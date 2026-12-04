"""The runner interface shared by the raw loop and the framework version (spec section 5.4)."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal, Protocol

from sqlalchemy.orm import Session

from src.core.clock import Clock
from src.core.config import Settings

# The typed outcomes of spec section 5.2, plus `out_of_scope`: with no query analysis yet, the model
# flags an off-topic message and code supplies the fixed refusal (see DECISIONS.md).
# `confirmation_requested` and `ticket_created` are set by code from what the action tools did.
Outcome = Literal[
    "answered",
    "confirmation_requested",
    "ticket_created",
    "needs_clarification",
    "not_found",
    "cannot_complete",
    "out_of_scope",
]
OUTCOMES: tuple[str, ...] = (
    "answered",
    "confirmation_requested",
    "ticket_created",
    "needs_clarification",
    "not_found",
    "cannot_complete",
    "out_of_scope",
)

ExitReason = Literal["completed", "max_steps", "model_error"]


@dataclass
class RunContext:
    """Everything one run needs. Tools read the customer from here, never from model arguments."""

    customer_id: str
    customer_name: str
    message: str
    db: Session
    clock: Clock
    settings: Settings
    history: list[dict] = field(default_factory=list)  # [{"role": "customer"|"assistant", "content": str}]
    conversation_id: str | None = None
    # What the action tools did in this run, e.g. {"type": "ticket", "ticket_number": "T-0501"}.
    effects: list[dict] = field(default_factory=list)


@dataclass
class AgentRun:
    run_id: str
    runner: str
    model: str
    status: Literal["completed", "stopped"]
    outcome: str | None
    exit_reason: str
    reply: str
    reason_code: str | None
    steps: list[dict]
    llm_calls: int
    input_tokens: int
    output_tokens: int
    cost_usd: float
    latency_ms: int

    def usage(self) -> dict:
        return {
            "llm_calls": self.llm_calls,
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "cost_usd": self.cost_usd,
            "latency_ms": self.latency_ms,
        }


class AgentRunner(Protocol):
    name: str

    async def run(self, context: RunContext) -> AgentRun: ...

    async def aclose(self) -> None: ...
