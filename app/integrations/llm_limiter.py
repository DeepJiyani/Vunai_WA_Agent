"""The shared model-call limiter.

Every process that calls a model (worker, evals, later the task runner) takes a slot
here first, so together they stay inside each model's free-tier limits, with chat
first. The provider counts requests per model: per minute, and per day from midnight
Pacific time. Each decision is made under a per-model advisory lock and ends by
reserving a row in ``llm_calls``, so two processes can never both take the last slot.
"""

import asyncio
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from datetime import time as clock_time
from zoneinfo import ZoneInfo

import asyncpg

from app.core.config import ModelLimits
from app.core.exceptions import AuthenticationError, IntegrationError, RateLimitExceededError
from app.core.logging import get_logger
from app.db.repos import llm_calls
from app.db.repos.llm_calls import CallStatus, Purpose, Window
from app.integrations.base import (
    AIGenerationResult,
    BaseAIClient,
    ChatMessage,
    ChatOptions,
    EmbedTask,
    SystemPrompt,
)
from app.integrations.fake_client import FAKE_MODEL
from app.integrations.throttle import DailyQuotaExhausted, is_daily_quota

logger = get_logger("integrations.llm_limiter")

QUOTA_TIMEZONE = ZoneInfo("America/Los_Angeles")  # the free tier's day starts at midnight here
UNLISTED_MODEL_LIMITS = ModelLimits(per_minute=5, per_day=20)  # the smallest free tier
MAX_SINGLE_WAIT_S = 60.0
MIN_WAIT_S = 0.05


@dataclass(frozen=True)
class Priority:
    day_share: float  # share of the model's daily limit this purpose may use
    minute_reserve: int  # calls a minute it must leave free for chat


PRIORITIES: dict[Purpose, Priority] = {
    "chat": Priority(day_share=1.0, minute_reserve=0),
    "memory": Priority(day_share=0.9, minute_reserve=2),
    "embed": Priority(day_share=1.0, minute_reserve=0),
    "task": Priority(day_share=0.9, minute_reserve=2),
    "browser": Priority(day_share=0.8, minute_reserve=2),
    "eval": Priority(day_share=0.7, minute_reserve=2),
    "smoke": Priority(day_share=0.7, minute_reserve=2),
}


@dataclass(frozen=True)
class Go:
    pass


@dataclass(frozen=True)
class Wait:
    seconds: float


@dataclass(frozen=True)
class DayFull:
    resets_at: datetime


Decision = Go | Wait | DayFull


class DailyLimitReached(DailyQuotaExhausted):
    """No more calls to this model today, for this purpose."""

    def __init__(self, model: str, resets_at: datetime) -> None:
        super().__init__(f"Daily call limit for {model} reached; it resets at {resets_at}.")
        self.model = model
        self.resets_at = resets_at


def quota_day(now: datetime) -> tuple[datetime, datetime]:
    """Start of the quota day that contains ``now``, and of the next one (Pacific midnights)."""
    today = now.astimezone(QUOTA_TIMEZONE).date()
    start = datetime.combine(today, clock_time(), QUOTA_TIMEZONE)
    return start, datetime.combine(today + timedelta(days=1), clock_time(), QUOTA_TIMEZONE)


def decide(
    window: Window, limits: ModelLimits, purpose: Purpose, *, now: datetime, resets_at: datetime
) -> Decision:
    """Whether a ``purpose`` call may start now, given the model's recent calls."""
    priority = PRIORITIES[purpose]
    if window.day_exhausted or window.today >= int(limits.per_day * priority.day_share):
        return DayFull(resets_at)
    if window.paused_until is not None and window.paused_until > now:
        return Wait((window.paused_until - now).total_seconds())
    cap = max(1, limits.per_minute - priority.minute_reserve)
    recent = window.minute_starts
    if len(recent) >= cap:
        # Enough of the oldest calls must leave the 60-second window to free one slot.
        frees_at = recent[len(recent) - cap] + timedelta(seconds=60)
        return Wait(max((frees_at - now).total_seconds(), MIN_WAIT_S))
    return Go()


def outcome(
    result: AIGenerationResult | None,
    error: BaseException | None,
    *,
    has_text: bool = True,
) -> tuple[CallStatus, str | None]:
    """The status and error code to record for a finished call.

    ``has_text`` is False for a call that returns no text (an embedding): it is fine
    without a result.
    """
    if error is None:
        if not has_text:
            return "ok", None
        problem = result.problem if result else "empty"
        return ("failed", problem) if problem else ("ok", None)
    if isinstance(error, asyncio.CancelledError):
        return "abandoned", "cancelled"
    if isinstance(error, RateLimitExceededError):
        return "failed", "quota_day" if is_daily_quota(error) else "quota_minute"
    if isinstance(error, AuthenticationError):
        return "failed", "auth"
    if isinstance(error, IntegrationError):
        return "failed", "network" if error.status_code == 504 else f"http_{error.status_code}"
    return "failed", "error"


class LlmLimiter:
    """Takes and records call slots in ``llm_calls``."""

    def __init__(self, pool: asyncpg.Pool, limits: Mapping[str, ModelLimits]) -> None:
        self._pool = pool
        self._limits = dict(limits)

    def limits_for(self, model: str) -> ModelLimits | None:
        """None for the fake model, which has no limits."""
        if model == FAKE_MODEL:
            return None
        return self._limits.get(model, UNLISTED_MODEL_LIMITS)

    async def try_acquire(
        self, model: str, purpose: Purpose, user_id: int | None = None
    ) -> int | Wait | DayFull:
        """Reserve a call slot and return its llm_calls id, or say why not."""
        limits = self.limits_for(model)
        async with self._pool.acquire() as conn, conn.transaction():
            if limits is not None:
                await llm_calls.lock_model(conn, model)
                now = await llm_calls.database_time(conn)
                day_start, resets_at = quota_day(now)
                window = await llm_calls.window(conn, model, now=now, day_start=day_start)
                decision = decide(window, limits, purpose, now=now, resets_at=resets_at)
                if not isinstance(decision, Go):
                    return decision
            return await llm_calls.reserve(conn, model=model, purpose=purpose, user_id=user_id)

    async def acquire(self, model: str, purpose: Purpose, user_id: int | None = None) -> int:
        """Wait for a free slot and reserve it.

        Raises:
            DailyLimitReached: the model's calls for today (for this purpose) are used up.
        """
        while True:
            decision = await self.try_acquire(model, purpose, user_id)
            if isinstance(decision, int):
                return decision
            if isinstance(decision, DayFull):
                raise DailyLimitReached(model, decision.resets_at)
            logger.info("Waiting %.1f s for a %s call slot on %s", decision.seconds, purpose, model)
            await asyncio.sleep(min(decision.seconds, MAX_SINGLE_WAIT_S))

    async def finish(
        self,
        call_id: int,
        *,
        latency_ms: int,
        result: AIGenerationResult | None = None,
        error: BaseException | None = None,
        has_text: bool = True,
    ) -> None:
        """Record how the call ended. A failure here is logged, never raised: the row
        stays reserved, still counts, and is marked abandoned later."""
        status, error_code = outcome(result, error, has_text=has_text)
        try:
            async with self._pool.acquire() as conn:
                await llm_calls.finish(
                    conn,
                    call_id,
                    status=status,
                    latency_ms=latency_ms,
                    usage=result.usage if result else None,
                    finish_reason=result.finish_reason if result else None,
                    error_code=error_code,
                )
        except Exception:
            logger.exception("Could not record the end of model call %s", call_id)


class LimitedClient(BaseAIClient):
    """A model client whose every chat call takes a limiter slot and is logged."""

    def __init__(
        self,
        client: BaseAIClient,
        limiter: LlmLimiter,
        *,
        purpose: Purpose,
        user_id: int | None = None,
    ) -> None:
        self.client = client
        self.limiter = limiter
        self.purpose: Purpose = purpose
        self.user_id = user_id

    async def generate_text(
        self, prompt: str, model: str | None = None, temperature: float | None = None
    ) -> AIGenerationResult:
        options = ChatOptions(model=model, temperature=temperature)
        return await self.generate_chat(None, [ChatMessage(role="user", content=prompt)], options)

    async def generate_chat(
        self,
        system: str | SystemPrompt | None,
        messages: list[ChatMessage],
        options: ChatOptions | None = None,
    ) -> AIGenerationResult:
        """Raises DailyLimitReached when the day's calls are used up, before or during the call."""
        options = options or ChatOptions()
        model = options.model
        if not model:
            raise ValueError("LimitedClient needs ChatOptions.model to count the call")

        call_id = await self.limiter.acquire(model, self.purpose, self.user_id)
        started = time.perf_counter()
        try:
            result = await self.client.generate_chat(system, messages, options)
        except BaseException as exc:
            await asyncio.shield(
                self.limiter.finish(call_id, latency_ms=_ms_since(started), error=exc)
            )
            if is_daily_quota(exc):
                raise DailyLimitReached(model, quota_day(datetime.now(UTC))[1]) from exc
            raise
        await self.limiter.finish(call_id, latency_ms=_ms_since(started), result=result)
        return result

    async def embed(
        self,
        texts: Sequence[str],
        *,
        model: str,
        task: EmbedTask,
        dimensions: int | None = None,
    ) -> list[list[float]]:
        """One request, one slot, whatever the number of texts.

        Raises DailyLimitReached when the embedding model's calls for today are used up.
        """
        if not texts:
            return []
        call_id = await self.limiter.acquire(model, self.purpose, self.user_id)
        started = time.perf_counter()
        try:
            vectors = await self.client.embed(texts, model=model, task=task, dimensions=dimensions)
        except BaseException as exc:
            await asyncio.shield(
                self.limiter.finish(
                    call_id, latency_ms=_ms_since(started), error=exc, has_text=False
                )
            )
            if is_daily_quota(exc):
                raise DailyLimitReached(model, quota_day(datetime.now(UTC))[1]) from exc
            raise
        await self.limiter.finish(call_id, latency_ms=_ms_since(started), has_text=False)
        return vectors

    async def check_connection(self) -> bool:
        return await self.client.check_connection()


def _ms_since(started: float) -> int:
    return round((time.perf_counter() - started) * 1000)
