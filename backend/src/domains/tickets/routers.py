"""Staff endpoints. There is no sign-in: staff type a name (a production system would authenticate)."""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from src.core.api_response import ok
from src.core.clock import Clock
from src.core.database import get_db
from src.core.dependencies import get_clock
from src.domains.tickets.services import approval_service, ticket_service

router = APIRouter(prefix="/staff", tags=["staff"])


class ApproveRequest(BaseModel):
    staff_name: str = Field(min_length=1, max_length=80)
    final_reply: str | None = Field(default=None, max_length=4000)


class RejectRequest(BaseModel):
    staff_name: str = Field(min_length=1, max_length=80)
    note: str = Field(min_length=1, max_length=2000)
    final_reply: str = Field(min_length=1, max_length=4000)


class InspectReturnRequest(BaseModel):
    staff_name: str = Field(min_length=1, max_length=80)
    result: Literal["received_ok", "received_not_ok", "not_received"]
    note: str | None = Field(default=None, max_length=2000)


@router.get("/tickets")
def list_tickets(request: Request, status: str | None = None, db: Session = Depends(get_db)) -> JSONResponse:
    return ok(request, {"tickets": ticket_service.list_tickets(db, status)})


@router.get("/tickets/{ticket_number}")
def get_ticket(
    ticket_number: str, request: Request, db: Session = Depends(get_db), clock: Clock = Depends(get_clock)
) -> JSONResponse:
    ticket = ticket_service.get_by_number(db, ticket_number)
    if ticket is None:
        raise approval_service.ticket_not_found()
    return ok(request, ticket_service.ticket_detail(db, ticket, clock))


@router.post("/tickets/{ticket_number}/approve")
def approve_ticket(
    ticket_number: str,
    body: ApproveRequest,
    request: Request,
    db: Session = Depends(get_db),
    clock: Clock = Depends(get_clock),
) -> JSONResponse:
    ticket = approval_service.approve(db, clock, ticket_number, body.staff_name.strip(), body.final_reply)
    return ok(request, ticket_service.ticket_detail(db, ticket, clock))


@router.post("/tickets/{ticket_number}/reject")
def reject_ticket(
    ticket_number: str,
    body: RejectRequest,
    request: Request,
    db: Session = Depends(get_db),
    clock: Clock = Depends(get_clock),
) -> JSONResponse:
    ticket = approval_service.reject(
        db, clock, ticket_number, body.staff_name.strip(), body.note, body.final_reply
    )
    return ok(request, ticket_service.ticket_detail(db, ticket, clock))


@router.post("/tickets/{ticket_number}/inspect-return")
def inspect_return(
    ticket_number: str,
    body: InspectReturnRequest,
    request: Request,
    db: Session = Depends(get_db),
    clock: Clock = Depends(get_clock),
) -> JSONResponse:
    """The warehouse result for a return: this, not the chat, is what pays or declines the refund."""
    ticket = approval_service.inspect_return(
        db, clock, ticket_number, body.staff_name.strip(), body.result, body.note
    )
    return ok(request, ticket_service.ticket_detail(db, ticket, clock))
