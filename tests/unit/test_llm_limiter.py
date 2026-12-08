"""The shared limiter's rules, without a database: quota day, decisions, outcomes."""

import asyncio
from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock

import pytest

from app.core.config import ModelLimits, Settings
from app.core.exceptions import AuthenticationError, GeminiIntegrationError, RateLimitExceededError
from app.db.repos.llm_calls import Purpose, Window
from app.integrations.base import AIGenerationResult
from app.integrations.llm_limiter import (
    UNLISTED_MODEL_LIMITS,
    DayFull,
    Go,
    LlmLimiter,
    Wait,
    decide,
    outcome,
    quota_day,
)

NOW = datetime(2026, 12, 9, 10, 0, tzinfo=UTC)
RESETS = NOW + timedelta(hours=5)
LIMITS = ModelLimits(per_minute=15, per_day=500)


def utc(*args: int) -> datetime:
    return datetime(*args, tzinfo=UTC)


@pytest.mark.parametrize(
    ("now", "start", "next_start"),
    [
        # Winter (PST, UTC-8): the day starts at 08:00 UTC, 1:30 PM in India.
        (utc(2026, 12, 9, 7, 59), utc(2026, 12, 8, 8), utc(2026, 12, 9, 8)),
        (utc(2026, 12, 9, 8, 0), utc(2026, 12, 9, 8), utc(2026, 12, 10, 8)),
        # Summer (PDT, UTC-7): 07:00 UTC.
        (utc(2026, 7, 1, 12), utc(2026, 7, 1, 7), utc(2026, 7, 2, 7)),
        # Daylight saving starts on 8 March 2026: that quota day has 23 hours.
        (utc(2026, 3, 8, 12), utc(2026, 3, 8, 8), utc(2026, 3, 9, 7)),
        # Daylight saving ends on 1 November 2026: that quota day has 25 hours.
        (utc(2026, 11, 1, 12), utc(2026, 11, 1, 7), utc(2026, 11, 2, 8)),
    ],
)
def test_quota_day_follows_pacific_midnight(
    now: datetime, start: datetime, next_start: datetime
) -> None:
    assert quota_day(now) == (start, next_start)


def window(
    minute: int = 0, today: int = 0, paused_until: datetime | None = None, day: bool = False
) -> Window:
    starts = [NOW - timedelta(seconds=50 - i) for i in range(minute)]  # oldest 50 s ago
    return Window(
        minute_starts=starts, today=max(today, minute), paused_until=paused_until,
        day_exhausted=day,
    )  # fmt: skip


def run(w: Window, purpose: Purpose = "chat", limits: ModelLimits = LIMITS):
    return decide(w, limits, purpose, now=NOW, resets_at=RESETS)


def test_chat_may_use_every_call_a_minute() -> None:
    assert run(window(minute=14)) == Go()
    wait = run(window(minute=15))
    assert isinstance(wait, Wait) and wait.seconds == pytest.approx(10)  # oldest leaves in 10 s


def test_other_purposes_leave_two_calls_a_minute_for_chat() -> None:
    assert run(window(minute=12), "eval") == Go()
    assert isinstance(run(window(minute=13), "eval"), Wait)
    assert isinstance(run(window(minute=13), "task"), Wait)
    assert run(window(minute=13), "chat") == Go()


def test_memory_work_leaves_room_for_chat_and_embeddings_do_not_need_to() -> None:
    assert run(window(minute=12), "memory") == Go()
    assert isinstance(run(window(minute=13), "memory"), Wait)
    assert run(window(minute=14), "embed") == Go()  # its own model: chat is not waiting on it


def test_wait_counts_how_many_calls_must_leave_the_window() -> None:
    wait = run(window(minute=15), "eval")  # cap 13: the 3rd oldest must leave
    assert isinstance(wait, Wait) and wait.seconds == pytest.approx(12)


@pytest.mark.parametrize(
    ("purpose", "allowed"),
    [
        ("chat", 500),
        ("embed", 500),
        ("memory", 450),
        ("task", 450),
        ("browser", 400),
        ("eval", 350),
    ],
)
def test_daily_share_per_purpose(purpose: Purpose, allowed: int) -> None:
    assert run(window(today=allowed - 1), purpose) == Go()
    assert run(window(today=allowed), purpose) == DayFull(RESETS)


def test_small_models_still_give_evals_a_call_a_minute() -> None:
    small = ModelLimits(per_minute=2, per_day=20)
    assert run(window(), "eval", small) == Go()
    assert isinstance(run(window(minute=1), "eval", small), Wait)


def test_a_429_per_minute_pauses_the_model() -> None:
    wait = run(window(paused_until=NOW + timedelta(seconds=40)))
    assert isinstance(wait, Wait) and wait.seconds == pytest.approx(40)
    assert run(window(paused_until=NOW - timedelta(seconds=1))) == Go()


def test_a_429_per_day_stops_every_purpose_until_the_reset() -> None:
    assert run(window(day=True), "chat") == DayFull(RESETS)


def test_outcomes_for_results() -> None:
    def result(**fields: object) -> AIGenerationResult:
        return AIGenerationResult(provider="gemini", model="m", **fields)  # type: ignore[arg-type]

    assert outcome(result(text="hi"), None) == ("ok", None)
    assert outcome(result(text=""), None) == ("failed", "empty")
    assert outcome(result(text="", refusal="safety"), None) == ("failed", "blocked")
    assert outcome(result(text="Kal", cut_off=True), None) == ("failed", "cut_off")


def test_a_call_without_text_is_fine_without_a_result() -> None:
    assert outcome(None, None, has_text=False) == ("ok", None)
    busy = GeminiIntegrationError("busy", status_code=503)
    assert outcome(None, busy, has_text=False) == ("failed", "http_503")


def test_outcomes_for_errors() -> None:
    per_day = RateLimitExceededError("gemini", "quota", details="PerDay quota exceeded")
    per_minute = RateLimitExceededError("gemini", "quota", details="PerMinute, retry in 20s")
    assert outcome(None, per_day) == ("failed", "quota_day")
    assert outcome(None, per_minute) == ("failed", "quota_minute")
    assert outcome(None, AuthenticationError()) == ("failed", "auth")
    assert outcome(None, GeminiIntegrationError("slow", status_code=504)) == ("failed", "network")
    assert outcome(None, GeminiIntegrationError("busy", status_code=503)) == ("failed", "http_503")
    assert outcome(None, asyncio.CancelledError()) == ("abandoned", "cancelled")
    assert outcome(None, ValueError("x")) == ("failed", "error")


def test_limits_per_model() -> None:
    limiter = LlmLimiter(MagicMock(), Settings(_env_file=None).LLM_LIMITS)  # type: ignore[call-arg]
    assert limiter.limits_for("gemini-3.5-flash-lite") == LIMITS
    assert limiter.limits_for("some-new-model") == UNLISTED_MODEL_LIMITS
    assert limiter.limits_for("fake") is None


def test_limits_can_be_set_as_json(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LLM_LIMITS", '{"gemini-x": {"per_minute": 30, "per_day": 1000}}')
    settings = Settings(_env_file=None)  # type: ignore[call-arg]
    assert settings.LLM_LIMITS == {"gemini-x": ModelLimits(per_minute=30, per_day=1000)}
