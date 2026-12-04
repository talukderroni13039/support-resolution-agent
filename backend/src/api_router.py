"""All routes under /api/v1."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from src.core.api_response import ok
from src.core.clock import Clock
from src.core.config import Settings
from src.core.database import get_db
from src.core.dependencies import get_app_settings, get_clock
from src.core.exceptions import ApiError
from src.domains.chat.routers import router as chat_router
from src.domains.chat.services import chat_service
from src.domains.orders import repositories as order_repositories
from src.domains.orders.models import Customer
from src.domains.tickets.routers import router as staff_router
from src.seeding import reset_and_seed

api_router = APIRouter(prefix="/api/v1")
api_router.include_router(chat_router)
api_router.include_router(staff_router)


@api_router.get("/demo/customers", tags=["demo"])
def demo_customers(request: Request, db: Session = Depends(get_db)) -> JSONResponse:
    """Seeded customers for the Chat tab's "signed in as" selector (there is no real sign-in)."""
    customers = order_repositories.list_customers(db)
    return ok(request, {"customers": [{"id": c.id, "name": c.name, "email": c.email} for c in customers]})


@api_router.get("/runs/{run_id}", tags=["runs"])
def get_run(run_id: str, request: Request, db: Session = Depends(get_db)) -> JSONResponse:
    return ok(request, chat_service.get_run(db, run_id))


@api_router.post("/dev/reset-data", tags=["dev"])
def reset_data(
    request: Request,
    db: Session = Depends(get_db),
    clock: Clock = Depends(get_clock),
    settings: Settings = Depends(get_app_settings),
) -> JSONResponse:
    if settings.app_env != "dev":
        raise ApiError("FORBIDDEN", "Resetting data is only allowed when APP_ENV=dev.", 403)
    engine = db.get_bind()
    db.close()
    return ok(request, {"seeded": reset_and_seed(engine, clock)})


@api_router.get("/health", tags=["health"])
def health(
    request: Request, db: Session = Depends(get_db), settings: Settings = Depends(get_app_settings)
) -> JSONResponse:
    try:
        db.execute(text("SELECT 1"))
        customers = db.scalar(select(func.count()).select_from(Customer)) or 0
        database = {"status": "ok", "seeded": customers > 0, "customers": customers}
    except Exception as exc:  # noqa: BLE001 - health must report, not raise
        database = {"status": "error", "detail": type(exc).__name__}
    return ok(
        request,
        {
            "status": "ok" if database["status"] == "ok" else "degraded",
            "app_env": settings.app_env,
            "database": database,
            "model": {
                "name": settings.llm_model,
                "runner": settings.agent_runner,
                "api_key_configured": settings.has_api_key,
            },
        },
    )
