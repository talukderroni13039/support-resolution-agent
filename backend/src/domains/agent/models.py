"""One row per agent run, with its full step trace (spec sections 8.2 and 9)."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal

from sqlalchemy import JSON, DateTime, ForeignKey, Integer, Numeric, String
from sqlalchemy.orm import Mapped, mapped_column

from src.core.database import Base


class AgentRunRecord(Base):
    __tablename__ = "agent_runs"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    conversation_id: Mapped[str | None] = mapped_column(ForeignKey("conversations.id"), nullable=True)
    runner: Mapped[str] = mapped_column(
        String
    )  # raw, framework, or code (a yes / no resolved without the model)
    model: Mapped[str] = mapped_column(String)
    status: Mapped[str] = mapped_column(String)  # completed, stopped
    outcome: Mapped[str | None] = mapped_column(String, nullable=True)
    exit_reason: Mapped[str] = mapped_column(String)
    analysis: Mapped[dict | None] = mapped_column(JSON, nullable=True)  # Week 2: query analysis
    steps: Mapped[list] = mapped_column(JSON)
    validation: Mapped[dict | None] = mapped_column(JSON, nullable=True)  # Week 2: output validation
    llm_calls: Mapped[int] = mapped_column(Integer, default=0)
    input_tokens: Mapped[int] = mapped_column(Integer, default=0)
    output_tokens: Mapped[int] = mapped_column(Integer, default=0)
    cost_usd: Mapped[Decimal] = mapped_column(Numeric(10, 5), default=0)
    latency_ms: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime)
