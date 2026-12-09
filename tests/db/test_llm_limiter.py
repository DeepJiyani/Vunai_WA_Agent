"""The shared limiter against Postgres (D13): caps under concurrency, every row counts,
the quota day, the eval share, and the call log written by LimitedClient."""

import asyncio
from datetime import timedelta

import asyncpg
import pytest

from app.core.config import ModelLimits
from app.core.exceptions import GeminiIntegrationError, RateLimitExceededError
from app.db.repos import llm_calls
from app.integrations.base import AIGenerationResult, ChatMessage, ChatOptions
from app.integrations.fake_client import FakeClient
from app.integrations.llm_limiter import (
    DailyLimitReached,
    DayFull,
    LimitedClient,
    LlmLimiter,
    Wait,
    quota_day,
)
from tests.db.helpers import row, value

MODEL = "gemini-test"
HELLO = [ChatMessage(role="user", content="hello")]


def limiter(pool: asyncpg.Pool, per_minute: int = 100, per_day: int = 1000) -> LlmLimiter:
    return LlmLimiter(pool, {MODEL: ModelLimits(per_minute=per_minute, per_day=per_day)})


async def add_calls(
    db: asyncpg.Connection,
    count: int,
    *,
    ago: timedelta = timedelta(0),
    status: str = "ok",
    error_code: str | None = None,
) -> None:
    """Insert calls that started ``ago`` before now (database time)."""
    for _ in range(count):
        await db.execute(
            "INSERT INTO llm_calls (purpose, model, status, error_code, started_at, finished_at) "
            "VALUES ('chat', $1, $2, $3, now() - $4::interval, now() - $4::interval)",
            MODEL,
            status,
            error_code,
            ago,
        )


async def test_concurrent_requests_never_exceed_the_minute_cap(worker_pool: asyncpg.Pool) -> None:
    shared = limiter(worker_pool, per_minute=5)
    outcomes = await asyncio.gather(*(shared.try_acquire(MODEL, "chat") for _ in range(20)))
    granted = [o for o in outcomes if isinstance(o, int)]
    assert len(granted) == 5
    assert all(isinstance(o, Wait) for o in outcomes if not isinstance(o, int))


async def test_a_reserved_row_from_a_dead_process_counts(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool
) -> None:
    await db.execute("INSERT INTO llm_calls (purpose, model) VALUES ('chat', $1)", MODEL)
    assert isinstance(await limiter(worker_pool, per_minute=1).try_acquire(MODEL, "chat"), Wait)


async def test_evals_stop_at_their_share_and_chat_goes_on(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool
) -> None:
    await add_calls(db, 7)
    shared = limiter(worker_pool, per_day=10)
    full = await shared.try_acquire(MODEL, "eval")
    assert isinstance(full, DayFull)
    assert isinstance(await shared.try_acquire(MODEL, "chat"), int)
    with pytest.raises(DailyLimitReached) as stopped:
        await shared.acquire(MODEL, "eval")
    assert stopped.value.resets_at == full.resets_at


async def test_memory_work_stops_at_its_share_and_chat_goes_on(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool
) -> None:
    await add_calls(db, 9)
    shared = limiter(worker_pool, per_day=10)
    assert isinstance(await shared.try_acquire(MODEL, "memory"), DayFull)
    chat = await shared.try_acquire(MODEL, "chat")
    assert isinstance(chat, int)
    assert await value(db, "SELECT purpose FROM llm_calls WHERE id = $1", chat) == "chat"


async def test_embeddings_count_under_their_own_model(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool
) -> None:
    embedding_model = "embedding-test"
    shared = LlmLimiter(
        worker_pool,
        {
            MODEL: ModelLimits(per_minute=1, per_day=10),
            embedding_model: ModelLimits(per_minute=100, per_day=1000),
        },
    )
    client = LimitedClient(FakeClient(), shared, purpose="embed")
    for _ in range(3):
        await client.embed(["a fact"], model=embedding_model, task="document")

    counted = await db.fetch("SELECT purpose, model, status FROM llm_calls")
    assert {tuple(r) for r in counted} == {("embed", embedding_model, "ok")} and len(counted) == 3
    # The chat model's single call a minute is still free.
    assert isinstance(await shared.try_acquire(MODEL, "chat"), int)


async def test_a_429_per_minute_pauses_and_a_429_per_day_stops(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool
) -> None:
    shared = limiter(worker_pool)
    await add_calls(db, 1, ago=timedelta(seconds=20), status="failed", error_code="quota_minute")
    paused = await shared.try_acquire(MODEL, "chat")
    assert isinstance(paused, Wait) and 35 < paused.seconds <= 40

    await add_calls(db, 1, status="failed", error_code="quota_day")
    assert isinstance(await shared.try_acquire(MODEL, "chat"), DayFull)


async def test_the_day_starts_at_pacific_midnight(db: asyncpg.Connection) -> None:
    now = await llm_calls.database_time(db)
    day_start, _ = quota_day(now)
    for started in (day_start - timedelta(seconds=1), day_start + timedelta(seconds=1)):
        await db.execute(
            "INSERT INTO llm_calls (purpose, model, status, started_at) "
            "VALUES ('chat', $1, 'ok', $2)",
            MODEL,
            started,
        )
    counted = await llm_calls.window(db, MODEL, now=now, day_start=day_start)
    assert counted.today == 1


async def test_other_models_do_not_count(db: asyncpg.Connection, worker_pool: asyncpg.Pool) -> None:
    await db.execute("INSERT INTO llm_calls (purpose, model) VALUES ('chat', 'other-model')")
    assert isinstance(await limiter(worker_pool, per_minute=1).try_acquire(MODEL, "chat"), int)


async def test_the_fake_model_is_logged_but_never_limited(worker_pool: asyncpg.Pool) -> None:
    shared = limiter(worker_pool, per_minute=1, per_day=1)
    outcomes = [await shared.try_acquire("fake", "chat") for _ in range(5)]
    assert all(isinstance(o, int) for o in outcomes)


async def test_limited_client_logs_a_good_call(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool
) -> None:
    client = LimitedClient(
        FakeClient(["Majama"]), limiter(worker_pool), purpose="chat", user_id=None
    )
    result = await client.generate_chat("SYSTEM", HELLO, ChatOptions(model=MODEL))

    assert result.text == "Majama"
    call = await row(db, "SELECT * FROM llm_calls")
    assert (call["status"], call["purpose"], call["model"]) == ("ok", "chat", MODEL)
    assert call["finish_reason"] == "STOP" and call["error_code"] is None
    assert call["input_tokens"] == (len("SYSTEM") + len("hello")) // 4
    assert call["latency_ms"] >= 0 and call["finished_at"] is not None


async def test_limited_client_logs_unusable_answers_and_errors(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool
) -> None:
    blocked = AIGenerationResult(text="", provider="gemini", model=MODEL, refusal="safety")
    error = RateLimitExceededError("gemini", "slow down", details="PerMinute")
    fake = FakeClient([blocked, error])
    client = LimitedClient(fake, limiter(worker_pool), purpose="eval")

    await client.generate_chat(None, HELLO, ChatOptions(model=MODEL))
    with pytest.raises(RateLimitExceededError):
        await client.generate_chat(None, HELLO, ChatOptions(model=MODEL))

    codes = await db.fetch("SELECT status, error_code FROM llm_calls ORDER BY id")
    assert [tuple(r) for r in codes] == [("failed", "blocked"), ("failed", "quota_minute")]


async def test_a_429_per_day_stops_the_model_until_the_reset(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool
) -> None:
    error = RateLimitExceededError("gemini", "quota", details="GenerateRequestsPerDay")
    shared = limiter(worker_pool)
    client = LimitedClient(FakeClient([error]), shared, purpose="chat")

    with pytest.raises(DailyLimitReached):
        await client.generate_chat(None, HELLO, ChatOptions(model=MODEL))
    assert await value(db, "SELECT error_code FROM llm_calls") == "quota_day"
    assert isinstance(await shared.try_acquire(MODEL, "chat"), DayFull)


async def test_limited_client_logs_an_embedding_as_one_call(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool
) -> None:
    fake = FakeClient()
    client = LimitedClient(fake, limiter(worker_pool), purpose="smoke", user_id=None)

    vectors = await client.embed(["one", "two", "three"], model=MODEL, task="document")
    assert await client.embed([], model=MODEL, task="document") == []  # no request, no row

    assert len(vectors) == 3 and len(fake.embed_calls) == 1
    call = await row(db, "SELECT * FROM llm_calls")
    assert (call["status"], call["purpose"], call["model"]) == ("ok", "smoke", MODEL)
    assert call["error_code"] is None and call["input_tokens"] is None
    assert call["finished_at"] is not None


async def test_limited_client_logs_a_failed_embedding(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool
) -> None:
    shared = limiter(worker_pool)
    fake = FakeClient()
    client = LimitedClient(fake, shared, purpose="smoke")

    fake.embed_error = GeminiIntegrationError("busy", status_code=503)
    with pytest.raises(GeminiIntegrationError):
        await client.embed(["one"], model=MODEL, task="query")
    fake.embed_error = RateLimitExceededError("gemini", "quota", details="EmbedRequestsPerDay")
    with pytest.raises(DailyLimitReached):
        await client.embed(["one"], model=MODEL, task="query")

    codes = await db.fetch("SELECT status, error_code FROM llm_calls ORDER BY id")
    assert [tuple(r) for r in codes] == [("failed", "http_503"), ("failed", "quota_day")]
    assert isinstance(await shared.try_acquire(MODEL, "smoke"), DayFull)


async def test_limited_client_needs_the_model(worker_pool: asyncpg.Pool) -> None:
    client = LimitedClient(FakeClient(), limiter(worker_pool), purpose="chat")
    with pytest.raises(ValueError, match="model"):
        await client.generate_chat(None, HELLO)


async def test_housekeeping_marks_abandoned_and_deletes_old_rows(db: asyncpg.Connection) -> None:
    await add_calls(db, 1, ago=timedelta(minutes=11), status="reserved")
    await add_calls(db, 1, ago=timedelta(minutes=1), status="reserved")
    await add_calls(db, 1, ago=timedelta(days=31))
    assert await llm_calls.mark_abandoned(db, older_than_minutes=10) == 1
    assert await llm_calls.delete_older_than(db, days=30) == 1
    statuses = await db.fetch("SELECT status FROM llm_calls ORDER BY started_at")
    assert [r["status"] for r in statuses] == ["abandoned", "reserved"]


async def test_finish_only_closes_a_reserved_row(db: asyncpg.Connection) -> None:
    call_id = await llm_calls.reserve(db, model=MODEL, purpose="chat", user_id=None)
    await llm_calls.finish(db, call_id, status="ok", latency_ms=10)
    await llm_calls.finish(db, call_id, status="failed", latency_ms=99, error_code="late")
    call = await row(db, "SELECT status, latency_ms FROM llm_calls WHERE id = $1", call_id)
    assert (call["status"], call["latency_ms"]) == ("ok", 10)


async def test_a_new_key_sets_the_days_calls_aside_and_keeps_them_as_records(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool
) -> None:
    shared = limiter(worker_pool, per_day=10)
    await add_calls(db, 10, ago=timedelta(minutes=5))
    await add_calls(db, 1, ago=timedelta(minutes=5), status="failed", error_code="quota_day")
    await add_calls(db, 3, ago=timedelta(days=2))  # an earlier quota day
    assert isinstance(await shared.try_acquire(MODEL, "chat"), DayFull)

    day_start, _ = quota_day(await llm_calls.database_time(db))
    assert await llm_calls.set_aside(db, since=day_start) == {MODEL: 11}
    assert await llm_calls.set_aside(db, since=day_start) == {}  # once is enough

    assert isinstance(await shared.try_acquire(MODEL, "chat"), int)
    names = await db.fetch("SELECT model, count(*) AS n FROM llm_calls GROUP BY 1 ORDER BY 1")
    assert [(r["model"], r["n"]) for r in names] == [
        (MODEL, 4),  # the earlier day, and the call just taken
        (MODEL + llm_calls.EARLIER_KEY, 11),
    ]
