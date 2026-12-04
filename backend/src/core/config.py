"""Settings. Every value has a default in code except the API key, which is read only from `.env`."""

from __future__ import annotations

import os
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from dotenv import load_dotenv

BACKEND_DIR = Path(__file__).resolve().parents[2]
REPO_ROOT = BACKEND_DIR.parent

load_dotenv(REPO_ROOT / ".env")


def _resolve_sqlite_url(url: str) -> str:
    """Make a relative SQLite path independent of the current working directory."""
    prefix = "sqlite:///"
    if url.startswith(prefix + "./") or (
        url.startswith(prefix) and not url.startswith(prefix + "/") and ":memory:" not in url
    ):
        relative = url[len(prefix) :]
        if not Path(relative).is_absolute():
            return prefix + (BACKEND_DIR / relative).resolve().as_posix()
    return url


@dataclass(frozen=True)
class Settings:
    app_env: str
    log_level: str
    anthropic_api_key: str | None
    llm_model: str
    llm_effort: str
    llm_max_tokens: int
    llm_timeout_seconds: float
    llm_max_retries: int
    agent_runner: str
    history_turns: int
    run_max_steps: int
    total_cost_budget_usd: float
    return_window_days: int
    damage_report_days: int
    warranty_days: int
    pending_action_ttl_minutes: int
    database_url: str
    cors_origins: list[str]

    @property
    def has_api_key(self) -> bool:
        key = self.anthropic_api_key
        return bool(key) and key != "your-key-here"


def load_settings() -> Settings:
    return Settings(
        app_env=os.getenv("APP_ENV", "dev"),
        log_level=os.getenv("LOG_LEVEL", "INFO"),
        anthropic_api_key=os.getenv("ANTHROPIC_API_KEY"),
        llm_model=os.getenv("LLM_MODEL", "claude-haiku-5-5"),
        llm_effort=os.getenv("LLM_EFFORT", "low"),
        llm_max_tokens=int(os.getenv("LLM_MAX_TOKENS", "4096")),
        llm_timeout_seconds=float(os.getenv("LLM_TIMEOUT_SECONDS", "30")),
        llm_max_retries=int(os.getenv("LLM_MAX_RETRIES", "2")),
        agent_runner=os.getenv("AGENT_RUNNER", "framework"),
        history_turns=int(os.getenv("HISTORY_TURNS", "6")),
        run_max_steps=int(os.getenv("RUN_MAX_STEPS", "8")),
        total_cost_budget_usd=float(os.getenv("TOTAL_COST_BUDGET_USD", "10")),
        return_window_days=int(os.getenv("RETURN_WINDOW_DAYS", "30")),
        damage_report_days=int(os.getenv("DAMAGE_REPORT_DAYS", "7")),
        warranty_days=int(os.getenv("WARRANTY_DAYS", "180")),
        pending_action_ttl_minutes=int(os.getenv("PENDING_ACTION_TTL_MINUTES", "30")),
        database_url=_resolve_sqlite_url(os.getenv("DATABASE_URL", "sqlite:///./data/app.db")),
        cors_origins=[o.strip() for o in os.getenv("CORS_ORIGINS", "http://localhost:4200").split(",") if o],
    )


@lru_cache
def get_settings() -> Settings:
    return load_settings()
