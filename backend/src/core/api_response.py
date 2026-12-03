"""One response envelope for every endpoint, plus the middleware and handlers that enforce it.

{"success": true,  "data": {...},  "meta": {"request_id": "...", "processing_time_ms": 0}}
{"success": false, "error": {"code": "...", "message": "..."}, "meta": {...}}
"""

from __future__ import annotations

import logging
import time
import uuid
from typing import Any

from fastapi import FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from src.core.exceptions import ApiError

logger = logging.getLogger(__name__)


def _meta(request: Request) -> dict:
    started = getattr(request.state, "started", None)
    return {
        "request_id": getattr(request.state, "request_id", None),
        "processing_time_ms": int((time.perf_counter() - started) * 1000) if started else 0,
    }


def ok(request: Request, data: Any, status_code: int = 200) -> JSONResponse:
    body = {"success": True, "data": jsonable_encoder(data), "meta": _meta(request)}
    return JSONResponse(body, status_code=status_code)


def fail(request: Request, code: str, message: str, status_code: int) -> JSONResponse:
    body = {"success": False, "error": {"code": code, "message": message}, "meta": _meta(request)}
    return JSONResponse(body, status_code=status_code)


def install(app: FastAPI) -> None:
    @app.middleware("http")
    async def request_context(request: Request, call_next):  # noqa: ANN001, ANN202
        request.state.request_id = f"req_{uuid.uuid4().hex[:12]}"
        request.state.started = time.perf_counter()
        try:
            response = await call_next(request)
        except Exception:  # noqa: BLE001 - last line of defence keeps the envelope
            logger.exception("Unhandled error on %s %s", request.method, request.url.path)
            response = fail(request, "INTERNAL_ERROR", "Something went wrong on our side.", 500)
        response.headers["X-Request-ID"] = request.state.request_id
        return response

    @app.exception_handler(ApiError)
    async def api_error(request: Request, exc: ApiError) -> JSONResponse:
        return fail(request, exc.code, exc.message, exc.status_code)

    @app.exception_handler(RequestValidationError)
    async def request_validation(request: Request, exc: RequestValidationError) -> JSONResponse:
        first = exc.errors()[0] if exc.errors() else {}
        field = ".".join(str(p) for p in first.get("loc", []) if p != "body")
        message = (
            f"{field}: {first.get('msg', 'Invalid request')}"
            if field
            else first.get("msg", "Invalid request")
        )
        return fail(request, "VALIDATION_ERROR", message, 422)

    @app.exception_handler(StarletteHTTPException)
    async def http_error(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        code = {404: "NOT_FOUND", 405: "METHOD_NOT_ALLOWED"}.get(exc.status_code, "HTTP_ERROR")
        return fail(request, code, str(exc.detail), exc.status_code)
