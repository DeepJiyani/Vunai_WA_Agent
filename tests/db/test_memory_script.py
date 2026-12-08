"""scripts/memory.py against the test database."""

import argparse
from datetime import UTC, datetime, timedelta

import asyncpg
import pytest

from app.core.config import Settings
from app.db.repos import memories, sessions
from scripts import memory
from tests.db.conftest import search_path
from tests.db.helpers import active_user, value

PHONE = "919800000001"
T0 = datetime(2026, 12, 10, 9, 0, tzinfo=UTC)


@pytest.fixture
def point_at_test_schema(
    monkeypatch: pytest.MonkeyPatch, test_dsn: str, schema_name: str, db: asyncpg.Connection
) -> None:
    """Run the script against the migrated throwaway schema."""
    dsn = f"{test_dsn}?options=-csearch_path%3D{search_path(schema_name)}"
    settings = Settings(_env_file=None, DATABASE_URL=dsn)  # type: ignore[call-arg]
    monkeypatch.setattr(memory, "get_settings", lambda: settings)


def args(*, show: bool = False, close_now: bool = False, phone: str = PHONE) -> argparse.Namespace:
    return argparse.Namespace(phone=phone, show=show, close_now=close_now)


@pytest.mark.usefixtures("point_at_test_schema")
async def test_show_lists_the_sessions_and_the_facts(
    db: asyncpg.Connection, capsys: pytest.CaptureFixture[str]
) -> None:
    user = await active_user(db, PHONE)
    old = await sessions.create(db, user_id=user.id, started_at=T0, close_after=T0)
    await sessions.close(db, old.id, summary="Talked about the exam.")
    failed = await sessions.create(db, user_id=user.id, started_at=T0, close_after=T0)
    await sessions.close(db, failed.id, summary=None, error="nothing to learn")
    later = T0 + timedelta(days=1)
    current = await sessions.create(db, user_id=user.id, started_at=later, close_after=later)
    await sessions.save_fold(
        db, current.id, rolling_summary="Planning a trip to Diu.", folded_through_id=1
    )
    await memories.add(db, user_id=user.id, kind="fact", text="Has a dog", importance=2)
    await memories.add(db, user_id=user.id, kind="profile", text="Name is મીરા", importance=5)

    assert await memory.run(args(show=True)) == 0

    out = capsys.readouterr().out
    assert "...0001" in out and PHONE not in out
    assert "Summary: Talked about the exam." in out
    assert "without a summary (nothing to learn)" in out
    assert "open, close due" in out and "Running notes: Planning a trip to Diu." in out
    assert "10 Dec 14:30 to 10 Dec 14:30" in out  # the user's time zone, not UTC
    assert out.index("Name is મીરા") < out.index("Has a dog")  # most important first
    assert "Facts (2," in out


@pytest.mark.usefixtures("point_at_test_schema")
async def test_close_now_makes_only_the_open_session_due(
    db: asyncpg.Connection, capsys: pytest.CaptureFixture[str]
) -> None:
    user = await active_user(db, PHONE)
    far = datetime.now(UTC) + timedelta(minutes=40)
    closed = await sessions.create(db, user_id=user.id, started_at=T0, close_after=far)
    await sessions.close(db, closed.id, summary="Done.")
    current = await sessions.create(db, user_id=user.id, started_at=T0, close_after=far)

    assert await memory.run(args(close_now=True)) == 0

    assert "1 open session(s)" in capsys.readouterr().out
    due = await sessions.next_due(db, user.id)
    assert due is not None and due.id == current.id
    assert await value(db, "SELECT close_after FROM sessions WHERE id = $1", closed.id) == far

    await sessions.close(db, current.id, summary="Done too.")
    assert await memory.run(args(close_now=True)) == 0
    assert "has no open session" in capsys.readouterr().out


@pytest.mark.usefixtures("point_at_test_schema")
async def test_an_unknown_number_fails() -> None:
    assert await memory.run(args(show=True, phone="919800000009")) == 1
