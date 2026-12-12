"""The vault against the database: storing, reading with a log, owners, rotation, deletion."""

from datetime import UTC, datetime, timedelta

import asyncpg
import pytest

from app.db.repos import users
from app.db.repos import vault as repo
from app.vault.crypto import MasterKey, VaultError, new_master_key_text
from app.vault.service import Vault, VaultUnavailable


def a_vault() -> Vault:
    return Vault(MasterKey.from_text(new_master_key_text()))


async def a_user(db: asyncpg.Connection, phone: str = "919800000001") -> int:
    return (await users.invite(db, phone=phone)).id


async def test_a_stored_value_reads_back_and_each_read_is_logged_without_it(
    db: asyncpg.Connection,
) -> None:
    vault, user = a_vault(), await a_user(db)
    item = await vault.store(db, user_id=user, kind="site_login", label="irctc.co.in", value=b"pw1")
    assert await vault.read(db, user_id=user, item_id=item.id, tool="test") == b"pw1"
    assert await vault.read(db, user_id=user, item_id=item.id, tool="test") == b"pw1"
    reads = await db.fetch("SELECT * FROM vault_reads WHERE item_id = $1", item.id)
    assert len(reads) == 2 and {r["tool"] for r in reads} == {"test"}
    sealed = await db.fetchval("SELECT sealed FROM vault_items")
    assert isinstance(sealed, bytes)
    assert b"pw1" not in sealed


async def test_another_user_cannot_read_an_item_or_open_a_copied_row(
    db: asyncpg.Connection,
) -> None:
    vault = a_vault()
    alice, bob = await a_user(db, "919800000001"), await a_user(db, "919800000002")
    item = await vault.store(db, user_id=alice, kind="otp", label="code", value=b"123456")
    await vault.store(db, user_id=bob, kind="otp", label="code", value=b"999999")
    with pytest.raises(VaultError):
        await vault.read(db, user_id=bob, item_id=item.id, tool="test")
    # Bob's row given Alice's sealed bytes still does not open: it is bound to its owner.
    await db.execute(
        "UPDATE vault_items SET sealed = (SELECT sealed FROM vault_items WHERE id = $1) "
        "WHERE user_id = $2",
        item.id,
        bob,
    )
    bob_item = (await repo.items(db, bob, "otp"))[0]
    with pytest.raises(VaultError):
        await vault.read(db, user_id=bob, item_id=bob_item.id, tool="test")


async def test_a_wrong_master_key_cannot_read(db: asyncpg.Connection) -> None:
    user = await a_user(db)
    item = await a_vault().store(db, user_id=user, kind="otp", label="code", value=b"1")
    with pytest.raises(VaultUnavailable):
        await a_vault().read(db, user_id=user, item_id=item.id, tool="test")


async def test_rotation_rewraps_every_key_and_items_stay_readable(db: asyncpg.Connection) -> None:
    old = a_vault()
    users_ = [await a_user(db, f"91980000000{i}") for i in range(3)]
    items = [
        await old.store(db, user_id=u, kind="otp", label="c", value=b"v%d" % u) for u in users_
    ]
    new = Vault(MasterKey.from_text(new_master_key_text()), old.master)
    assert await new.rotate(db) == 3
    after = Vault(new.master)  # the old key is gone from .env
    for u, item in zip(users_, items, strict=True):
        assert await after.read(db, user_id=u, item_id=item.id, tool="t") == b"v%d" % u
    assert await after.unknown_master_ids(db) == []
    assert await old.unknown_master_ids(db) == [new.master.id]


async def test_replace_and_activate_and_expired_pending_items_go(db: asyncpg.Connection) -> None:
    vault, user = a_vault(), await a_user(db)
    item = await vault.store(
        db, user_id=user, kind="google_token", label="r•••@gmail.com", value=b"a",
        expires_at=datetime.now(UTC) - timedelta(minutes=1),
    )  # fmt: skip
    await vault.replace(db, user_id=user, item_id=item.id, value=b"b")
    assert await vault.read(db, user_id=user, item_id=item.id, tool="t") == b"b"
    kept = await vault.store(db, user_id=user, kind="site_login", label="x", value=b"c",
                             expires_at=datetime.now(UTC) - timedelta(minutes=1))  # fmt: skip
    assert await repo.activate(db, user, kept.id)
    assert await repo.delete_expired(db) == 1
    assert [i.id for i in await repo.items(db, user, "site_login", status="active")] == [kept.id]


async def test_deleting_the_user_removes_keys_items_and_reads(db: asyncpg.Connection) -> None:
    vault, user = a_vault(), await a_user(db)
    item = await vault.store(db, user_id=user, kind="otp", label="c", value=b"1")
    await vault.read(db, user_id=user, item_id=item.id, tool="t")
    await users.delete(db, user)
    for table in ("user_keys", "vault_items", "vault_reads"):
        assert await db.fetchval(f"SELECT count(*) FROM {table}") == 0


async def test_the_services_refuse_to_start_without_the_key_that_locked_the_vault(
    db: asyncpg.Connection,
) -> None:
    from app.vault.service import vault_problems

    assert await vault_problems(db, None) == []  # an empty vault needs no key
    vault, user = a_vault(), await a_user(db)
    await vault.store(db, user_id=user, kind="otp", label="c", value=b"1")
    assert await vault_problems(db, vault) == []
    assert "not set" in (await vault_problems(db, None))[0]
    assert "does not match" in (await vault_problems(db, a_vault()))[0]
