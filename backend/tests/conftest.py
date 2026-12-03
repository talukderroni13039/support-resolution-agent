"""Shared fixtures: a fixed clock, an in-memory seeded database, and settings with no API key."""

from __future__ import annotations

import dataclasses
from collections.abc import Callable, Iterator

import pytest
from sqlalchemy import Engine
from sqlalchemy.orm import Session

from src.core.clock import FixedClock
from src.core.config import Settings, load_settings
from src.core.database import create_all, make_engine
from src.domains.agent.runner import RunContext
from src.seeding import seed_database

NOW = "2026-12-04T12:00:00Z"


@pytest.fixture
def clock() -> FixedClock:
    return FixedClock(NOW)


@pytest.fixture
def settings() -> Settings:
    # Defaults from code, never the developer's .env values or key.
    return dataclasses.replace(
        load_settings(),
        anthropic_api_key=None,
        app_env="dev",
        agent_runner="raw",
        history_turns=6,
        run_max_steps=8,
        return_window_days=30,
        damage_report_days=7,
        warranty_days=180,
    )


@pytest.fixture
def engine(clock: FixedClock) -> Iterator[Engine]:
    engine = make_engine("sqlite://")
    create_all(engine)
    with Session(engine) as session:
        seed_database(session, clock)
    yield engine
    engine.dispose()


@pytest.fixture
def db(engine: Engine) -> Iterator[Session]:
    with Session(engine, expire_on_commit=False) as session:
        yield session


@pytest.fixture
def make_context(db: Session, clock: FixedClock, settings: Settings) -> Callable[..., RunContext]:
    names = {"cus_maya": "Maya Patel", "cus_lina": "Lina Haddad", "cus_daniel": "Daniel Kim"}

    def factory(
        message: str = "hello", customer_id: str = "cus_maya", history: list[dict] | None = None
    ) -> RunContext:
        return RunContext(
            customer_id=customer_id,
            customer_name=names.get(customer_id, "Customer"),
            message=message,
            db=db,
            clock=clock,
            settings=settings,
            history=history or [],
        )

    return factory
