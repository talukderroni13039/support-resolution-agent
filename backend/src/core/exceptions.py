"""API errors with a stable code (spec section 10)."""

from __future__ import annotations


class ApiError(Exception):
    def __init__(self, code: str, message: str, status_code: int) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code


def validation_error(message: str) -> ApiError:
    return ApiError("VALIDATION_ERROR", message, 422)


def session_not_found() -> ApiError:
    return ApiError("SESSION_NOT_FOUND", "No chat session with that ID.", 404)


def not_found(what: str) -> ApiError:
    return ApiError("NOT_FOUND", f"{what} not found.", 404)


def llm_error(code: str, message: str) -> ApiError:
    return ApiError(
        code if code == "LLM_TIMEOUT" else "LLM_ERROR", message, 504 if code == "LLM_TIMEOUT" else 502
    )
