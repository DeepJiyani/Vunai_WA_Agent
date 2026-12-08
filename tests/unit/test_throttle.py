"""Rate limiting and retries for provider calls (moved from evals/throttle.py)."""

import time

import pytest

from app.core.exceptions import GeminiIntegrationError, RateLimitExceededError
from app.integrations import throttle


def _failing_call(*errors: Exception):
    """An async call that raises the given errors in turn, then succeeds."""
    remaining = list(errors)
    calls: list[int] = []

    async def call() -> str:
        calls.append(1)
        if remaining:
            raise remaining.pop(0)
        return "ok"

    return call, calls


async def test_retries_transient_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(throttle, "RETRY_BASE_DELAY_S", 0)
    call, calls = _failing_call(GeminiIntegrationError("busy", status_code=503))
    assert await throttle.call_with_retry(call, throttle.RateLimiter()) == "ok"
    assert len(calls) == 2


async def test_does_not_retry_client_errors() -> None:
    call, calls = _failing_call(GeminiIntegrationError("bad request", status_code=400))
    with pytest.raises(GeminiIntegrationError):
        await throttle.call_with_retry(call, throttle.RateLimiter())
    assert len(calls) == 1


async def test_daily_quota_stops_immediately() -> None:
    details = {"quotaId": "GenerateRequestsPerDayPerProjectPerModel-FreeTier"}
    call, calls = _failing_call(RateLimitExceededError("gemini", "quota", details=details))
    with pytest.raises(throttle.DailyQuotaExhausted):
        await throttle.call_with_retry(call, throttle.RateLimiter())
    assert len(calls) == 1


async def test_rate_limiter_spaces_calls() -> None:
    limiter = throttle.RateLimiter(rpm=600)  # one call every 0.1 s
    started = time.monotonic()
    for _ in range(3):
        await limiter.wait()
    assert time.monotonic() - started >= 0.18
