"""scripts/add_user.py against the test database."""

import argparse

import asyncpg
import pytest

from app.core.config import Settings
from app.db.repos import users
from app.messaging import privacy
from scripts import add_user
from tests.db.conftest import search_path

HASH_KEY = "a-key-for-the-add-user-tests-only"


@pytest.fixture
def point_at_test_schema(
    monkeypatch: pytest.MonkeyPatch, test_dsn: str, schema_name: str, db: asyncpg.Connection
) -> None:
    """Run the script against the migrated throwaway schema."""
    dsn = f"{test_dsn}?options=-csearch_path%3D{search_path(schema_name)}"
    settings = Settings(_env_file=None, DATABASE_URL=dsn, DATA_HASH_KEY=HASH_KEY)  # type: ignore[call-arg]
    monkeypatch.setattr(add_user, "get_settings", lambda: settings)


async def status_of(db: asyncpg.Connection, user_id: int) -> str:
    user = await users.get(db, user_id)
    assert user is not None
    return user.status


def args(**values: object) -> argparse.Namespace:
    defaults = {"phone": None, "block": None, "unblock": None, "list": False, "force": False}
    return argparse.Namespace(**{**defaults, "name": None, "language": None, **values})


@pytest.mark.usefixtures("point_at_test_schema")
async def test_invite_block_unblock_and_list(
    db: asyncpg.Connection, capsys: pytest.CaptureFixture[str]
) -> None:
    assert await add_user.run(args(phone="919800000001", language="gu")) == 0
    user = await users.find(db, wa_user_id=None, phone="919800000001")
    assert user is not None and user.status == "invited" and user.language == "gu"

    assert await add_user.run(args(block="919800000001")) == 0
    assert await status_of(db, user.id) == "blocked"
    assert await add_user.run(args(unblock="919800000001")) == 0
    assert await status_of(db, user.id) == "invited"

    assert await add_user.run(args(list=True)) == 0
    out = capsys.readouterr().out
    assert "...0001" in out and "919800000001" not in out


@pytest.mark.usefixtures("point_at_test_schema")
async def test_blocking_an_unknown_number_fails() -> None:
    assert await add_user.run(args(block="919800000009")) == 1


def test_phone_number_is_normalised() -> None:
    assert add_user.phone_number("+91 98000 00001") == "919800000001"
    with pytest.raises(argparse.ArgumentTypeError):
        add_user.phone_number("123")


# --- a number whose owner asked for deletion, or sent STOP (D17) -----------------------------


@pytest.mark.usefixtures("point_at_test_schema")
async def test_a_number_that_asked_for_deletion_is_refused_unless_forced(
    db: asyncpg.Connection, capsys: pytest.CaptureFixture[str]
) -> None:
    phone = "919800000001"
    await add_user.run(args(phone=phone))
    user = await users.find(db, wa_user_id=None, phone=phone)
    assert user is not None
    async with db.transaction():
        await privacy.delete_user(db, user, hash_key=HASH_KEY)
    assert await users.find(db, wa_user_id=None, phone=phone) is None

    assert await add_user.run(args(phone=phone)) == 1
    assert "asked for their data to be deleted" in capsys.readouterr().err
    assert await add_user.run(args(unblock=phone)) == 1
    assert await users.find(db, wa_user_id=None, phone=phone) is None
    assert await db.fetchval("SELECT count(*) FROM deleted_contacts") == 1

    assert await add_user.run(args(phone=phone, force=True)) == 0
    again = await users.find(db, wa_user_id=None, phone=phone)
    assert again is not None and again.status == "invited" and again.id != user.id
    assert await db.fetchval("SELECT count(*) FROM deleted_contacts") == 0  # the marker is gone

    assert await add_user.run(args(phone="919800000002")) == 0  # other numbers are not touched


@pytest.mark.usefixtures("point_at_test_schema")
async def test_a_number_that_sent_stop_stays_stopped_unless_forced(
    db: asyncpg.Connection, capsys: pytest.CaptureFixture[str]
) -> None:
    phone = "919800000001"
    await add_user.run(args(phone=phone))
    user = await users.find(db, wa_user_id=None, phone=phone)
    assert user is not None
    await users.set_status_by_id(db, user.id, "stopped")

    assert await add_user.run(args(phone=phone)) == 0
    assert await status_of(db, user.id) == "stopped"
    assert "START" in capsys.readouterr().out

    assert await add_user.run(args(phone=phone, force=True)) == 0
    assert await status_of(db, user.id) == "invited"


async def test_inviting_needs_the_hash_key(
    monkeypatch: pytest.MonkeyPatch,
    test_dsn: str,
    schema_name: str,
    db: asyncpg.Connection,
    capsys: pytest.CaptureFixture[str],
) -> None:
    dsn = f"{test_dsn}?options=-csearch_path%3D{search_path(schema_name)}"
    settings = Settings(_env_file=None, DATABASE_URL=dsn, DATA_HASH_KEY="")  # type: ignore[call-arg]
    monkeypatch.setattr(add_user, "get_settings", lambda: settings)

    assert await add_user.run(args(phone="919800000001")) == 1
    assert "DATA_HASH_KEY" in capsys.readouterr().err
    assert await add_user.run(args(list=True)) == 0  # listing and blocking need no key
