"""Client-side rate limiting and retries for provider calls (bot and evals)."""

import asyncio
import re
import time
from collections.abc import Awaitable, Callable
from typing import TypeVar

from app.core.exceptions import IntegrationError

T = TypeVar("T")

SEND_ATTEMPTS = 4
RETRY_BASE_DELAY_S = 5.0
MAX_RETRY_DELAY_S = 120.0
# Google rate-limit errors say e.g. "Please retry in 41.2s".
_RETRY_HINT = re.compile(r"retry in ([\d.]+)\s*s", re.IGNORECASE)
# Quota ids such as "GenerateRequestsPerDayPerProjectPerModel-FreeTier".
_DAILY_QUOTA = re.compile(r"per\s*day", re.IGNORECASE)


class DailyQuotaExhausted(Exception):
    """The provider's daily request quota is used up; retrying today won't help."""


class RateLimiter:
    """Space calls evenly so at most ``rpm`` start per minute (0 = unlimited)."""

    def __init__(self, rpm: float = 0) -> None:
        self.interval_s = 60.0 / rpm if rpm > 0 else 0.0
        self._next_start = 0.0
        self._lock = asyncio.Lock()

    async def wait(self) -> None:
        async with self._lock:
            delay = self._next_start - time.monotonic()
            if delay > 0:
                await asyncio.sleep(delay)
            self._next_start = time.monotonic() + self.interval_s


def _describe(exc: Exception) -> str:
    return f"{exc} {getattr(exc, 'details', '')}"


def _is_transient(exc: Exception) -> bool:
    """Rate limits, overload and network errors are worth retrying."""
    return isinstance(exc, IntegrationError) and (exc.status_code == 429 or exc.status_code >= 502)


def _is_daily_quota(exc: Exception) -> bool:
    is_rate_limit = isinstance(exc, IntegrationError) and exc.status_code == 429
    return is_rate_limit and _DAILY_QUOTA.search(_describe(exc)) is not None


def _retry_delay(exc: Exception, attempt: int) -> float:
    """Use the provider's suggested wait when it gives one, else exponential backoff."""
    hint = _RETRY_HINT.search(_describe(exc))
    delay = float(hint.group(1)) + 1 if hint else RETRY_BASE_DELAY_S * 2 ** (attempt - 1)
    return min(delay, MAX_RETRY_DELAY_S)


async def call_with_retry(call: Callable[[], Awaitable[T]], limiter: RateLimiter) -> T:
    """Run ``call`` under ``limiter``, retrying transient provider errors.

    Raises:
        DailyQuotaExhausted: when the error names a per-day quota.
    """
    for attempt in range(1, SEND_ATTEMPTS + 1):
        await limiter.wait()
        try:
            return await call()
        except Exception as exc:
            if _is_daily_quota(exc):
                raise DailyQuotaExhausted(str(exc)) from exc
            if attempt == SEND_ATTEMPTS or not _is_transient(exc):
                raise
            await asyncio.sleep(_retry_delay(exc, attempt))
    raise AssertionError("unreachable")
