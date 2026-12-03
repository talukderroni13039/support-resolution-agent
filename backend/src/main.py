"""FastAPI app. Run from `backend/`: `uv run uvicorn src.main:app --reload` (docs at /docs)."""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from src.api_router import api_router
from src.core import api_response
from src.core.config import get_settings
from src.core.database import create_all, get_engine


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    create_all(get_engine())  # tables are created at startup; the seed script fills them
    yield


def create_app() -> FastAPI:
    settings = get_settings()
    logging.basicConfig(level=settings.log_level, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    app = FastAPI(title="StepUp Shoes Support Resolution Agent", version="0.1.0", lifespan=lifespan)
    api_response.install(app)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_methods=["*"],
        allow_headers=["*"],
        expose_headers=["X-Request-ID"],
    )
    app.include_router(api_router)
    return app


app = create_app()
