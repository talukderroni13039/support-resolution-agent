"""Chat endpoints. Routers hold no logic; they call the chat service."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from src.core.api_response import ok
from src.core.clock import Clock
from src.core.config import Settings
from src.core.database import get_db
from src.core.dependencies import get_analyzer, get_app_settings, get_clock, get_runner
from src.domains.agent.runner import AgentRunner
from src.domains.chat.schemas import ChatMessageRequest, CreateSessionRequest
from src.domains.chat.services import chat_service
from src.domains.chat.services.query_analysis import QueryAnalyzer

router = APIRouter(prefix="/chat", tags=["chat"])


@router.post("/sessions")
def create_session(
    body: CreateSessionRequest,
    request: Request,
    db: Session = Depends(get_db),
    clock: Clock = Depends(get_clock),
) -> JSONResponse:
    return ok(request, chat_service.start_session(db, body.customer_id, clock), status_code=201)


@router.get("/sessions/{session_id}/messages")
def get_session_messages(
    session_id: str,
    request: Request,
    customer_id: str | None = None,
    db: Session = Depends(get_db),
    clock: Clock = Depends(get_clock),
) -> JSONResponse:
    return ok(request, chat_service.load_session(db, session_id, clock, customer_id))


@router.post("/messages")
async def send_message(
    body: ChatMessageRequest,
    request: Request,
    db: Session = Depends(get_db),
    clock: Clock = Depends(get_clock),
    settings: Settings = Depends(get_app_settings),
    runner: AgentRunner = Depends(get_runner),
    analyzer: QueryAnalyzer | None = Depends(get_analyzer),
) -> JSONResponse:
    data = await chat_service.handle_message(
        db,
        runner,
        clock,
        settings,
        body.session_id,
        body.message,
        body.include_trace,
        analyzer=analyzer,
        customer_id=body.customer_id,
    )
    return ok(request, data)
