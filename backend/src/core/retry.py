"""Retries with exponential backoff for calls that leave the process (carrier, email, model).

Only errors marked transient are retried. Everything else fails at once, because retrying a request
that is wrong (bad arguments, a rejected key) only wastes time.
"""

from __future__ import annotations

import asyncio
import os
import time
from collections.abc import Awaitable, Callable

# Seconds before the first retry; each later retry doubles it. Tests set this to 0.
BASE_DELAY_SECONDS = float(os.getenv("RETRY_BASE_DELAY_SECONDS", "0.2"))
MAX_DELAY_SECONDS = 2.0
DEFAULT_RETRIES = 2


class TransientError(Exception):
    """A failure worth retrying: a timeout, a dropped connection, a 429 or 5xx."""


def backoff_delay(attempt: int, base: float | None = None) -> float:
    """Delay before retry number `attempt` (1-based): base, 2x base, 4x base, capped."""
    base = BASE_DELAY_SECONDS if base is None else base
    return min(MAX_DELAY_SECONDS, base * (2 ** (attempt - 1)))


def retry_call[T](
    fn: Callable[[], T],
    *,
    retries: int = DEFAULT_RETRIES,
    retry_on: tuple[type[BaseException], ...] = (TransientError,),
    on_retry: Callable[[int, BaseException], None] | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> T:
    """Call `fn`; on a transient error wait and try again, up to `retries` more times."""
    attempt = 0
    while True:
        try:
            return fn()
        except retry_on as exc:
            attempt += 1
            if attempt > retries:
                raise
            if on_retry:
                on_retry(attempt, exc)
            sleep(backoff_delay(attempt))


async def retry_async[T](
    fn: Callable[[], Awaitable[T]],
    *,
    retries: int = DEFAULT_RETRIES,
    should_retry: Callable[[BaseException], bool],
    on_retry: Callable[[int, BaseException], None] | None = None,
) -> T:
    """The async version, for model calls. `should_retry` decides per error."""
    attempt = 0
    while True:
        try:
            return await fn()
        except Exception as exc:  # noqa: BLE001 - `should_retry` decides; everything else is re-raised
            attempt += 1
            if attempt > retries or not should_retry(exc):
                raise
            if on_retry:
                on_retry(attempt, exc)
            await asyncio.sleep(backoff_delay(attempt))
