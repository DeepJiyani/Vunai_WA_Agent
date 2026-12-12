"""The memory eval runner, played with a fake model in the test's own schema."""

import dataclasses
from datetime import date
from pathlib import Path

import asyncpg
import pytest

from app.core.config import Settings
from app.core.exceptions import RateLimitExceededError
from app.integrations.fake_client import FakeClient
from evals import memory_runner
from evals.memory_runner import EvalLimiter, NoWhatsApp, ScenarioPlay, make_older
from evals.memory_scenarios import MemoryScenario, load_memory_scenarios
from tests.db.helpers import value
from tests.support.chat import turn_deps
from tests.support.fakes import ClosingModel

SCENARIO = """
- id: told-then-asked
  title: Told, then asked two days later
  sessions:
    - days_ago: 2
      turns:
        - user: "maru naam Hetal chhe, hu Bhavnagar ma rahu chhu"
    - days_ago: 0
      turns:
        - user: "hu kya rahu chhu, yaad chhe?"
          recall: [[Bhavnagar]]
          absent: [Indore]
  facts:
    - have: [[Bhavnagar]]
      lack: [Indore]
"""
LIVES = {"action": "add", "kind": "fact", "text": "Lives in Bhavnagar", "importance": 4}


def scenario(tmp_path: Path) -> MemoryScenario:
    (tmp_path / "one.yaml").write_text(SCENARIO, encoding="utf-8")
    return load_memory_scenarios(date(2026, 12, 16), tmp_path)[0]


def play(
    pool: asyncpg.Pool, schema: str, model: FakeClient, played: MemoryScenario
) -> ScenarioPlay:
    deps = turn_deps(pool, NoWhatsApp(), model)
    limiter = EvalLimiter(pool, Settings(_env_file=None).LLM_LIMITS)  # type: ignore[call-arg]
    deps = dataclasses.replace(
        deps, limiter=limiter, embedder=dataclasses.replace(deps.embedder, limiter=limiter)
    )
    return ScenarioPlay(deps, schema, played)


async def test_a_scenario_is_played_through_the_real_turn_and_close(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool, schema_name: str, tmp_path: Path
) -> None:
    model = ClosingModel("Hetal lives in Bhavnagar.", [LIVES])

    result = await play(worker_pool, schema_name, model, scenario(tmp_path)).run()

    assert result.error == "" and result.complete
    assert [turn.said for turn in result.turns] == [
        "maru naam Hetal chhe, hu Bhavnagar ma rahu chhu",
        "hu kya rahu chhu, yaad chhe?",
    ]
    assert "remembers: Lives in Bhavnagar" in result.turns[1].reply  # the fake shows its notes
    assert all(check.passed for check in result.checks), result.checks
    assert result.stored[0].facts == ["Lives in Bhavnagar"]
    assert result.stored[0].summaries == ["Hetal lives in Bhavnagar."]
    assert len(model.summaries) == 1  # the first session was closed before the second
    # Two days passed between the sessions, and every call counts as an eval of no user.
    first_message_age = await value(db, "SELECT now() - min(created_at) FROM messages")
    assert first_message_age.days == 2
    assert await value(db, "SELECT count(*) FROM llm_calls WHERE purpose <> 'eval'") == 0
    assert await value(db, "SELECT count(*) FROM llm_calls WHERE user_id IS NOT NULL") == 0


async def test_a_reply_without_the_fact_fails_its_checks(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool, schema_name: str, tmp_path: Path
) -> None:
    model = ClosingModel("They talked.", [])  # nothing was learned

    result = await play(worker_pool, schema_name, model, scenario(tmp_path)).run()

    failed = [check.name for check in result.checks if not check.passed]
    assert failed == ["reply has Bhavnagar", "a fact has Bhavnagar"]


async def test_a_session_that_cannot_be_closed_ends_the_scenario_with_an_error(
    db: asyncpg.Connection,
    worker_pool: asyncpg.Pool,
    schema_name: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(memory_runner, "BETWEEN_CLOSE_TRIES_S", 0.0)
    model = ClosingModel("A summary.", "this is not JSON")

    result = await play(worker_pool, schema_name, model, scenario(tmp_path)).run()

    assert "closed without a summary" in result.error
    assert len(model.extractions) == 3  # every close attempt was made
    assert len(result.turns) == 1


async def test_the_providers_daily_limit_stops_the_run_for_a_resume(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool, schema_name: str, tmp_path: Path
) -> None:
    day_over = RateLimitExceededError("gemini", "quota", details="GenerateRequestsPerDay")
    model = ClosingModel("A summary.", [LIVES])
    model.queue(day_over)

    with pytest.raises(memory_runner.DayUsedUp):
        await play(worker_pool, schema_name, model, scenario(tmp_path)).run()


async def test_time_passes_for_every_stored_moment(
    db: asyncpg.Connection, schema_name: str
) -> None:
    await db.execute(
        "INSERT INTO users (phone, status) VALUES ('919800000001', 'active');"
        "INSERT INTO jobs (kind, due_at) VALUES ('x', now())"
    )

    await make_older(db, schema_name, 1.5)

    age = await value(db, "SELECT now() - created_at FROM users")
    assert round(age.total_seconds() / 3600) == 36
    # Seconds pass while every table is moved (more tables each phase): allow a minute.
    job_age = (await value(db, "SELECT now() - due_at FROM jobs")).total_seconds()
    assert abs(job_age - 36 * 3600) < 60


async def test_a_scenario_runs_in_a_schema_of_its_own_that_is_dropped_afterwards(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool, test_dsn: str, tmp_path: Path
) -> None:
    settings = Settings(
        _env_file=None,  # type: ignore[call-arg]
        ENVIRONMENT="testing",
        LLM_PROVIDER="fake",
        DATA_HASH_KEY="a-key-for-tests-only-" * 2,
    )
    limiter = EvalLimiter(worker_pool, settings.LLM_LIMITS)  # counts in the test's schema
    schemas = "SELECT count(*) FROM pg_namespace WHERE nspname LIKE 'memeval_%'"
    before = await value(db, schemas)

    result = await memory_runner.run_memory_scenario(
        test_dsn, settings, limiter, scenario(tmp_path)
    )

    assert result.error == "" and len(result.turns) == 2
    assert result.model == "fake"
    assert await value(db, schemas) == before
    assert await value(db, "SELECT count(*) FROM llm_calls WHERE purpose = 'eval'") == 4


def test_memory_evals_refuse_a_database_that_is_not_for_tests() -> None:
    with pytest.raises(memory_runner.EvalError, match="_test"):
        memory_runner.require_test_database("postgresql://u@localhost:5432/wa_agent")
