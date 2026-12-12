"""The vault tools in the worker's turn (Phase 7): links, logins, disconnecting Google."""

import dataclasses
import json
from datetime import UTC, datetime

import asyncpg
import pytest

from app.agent.firewall import Firewall
from app.agent.tools import default_registry
from app.agent.tools.gmail import MailAccess
from app.agent.tools.vault import VaultAccess
from app.core.config import Settings
from app.db.repos import accounts
from app.db.repos import vault as vault_repo
from app.integrations.fake_client import FAKE_MODEL, FakeClient, fake_tool_turn
from app.vault.crypto import new_master_key_text
from app.vault.google import GoogleAccess
from app.vault.google_oauth import SCOPES, Tokens
from app.vault.service import Vault
from app.worker import command_turn, model_call
from app.worker.turn import run_turn
from tests.conftest import ADMIN_KEY
from tests.db.helpers import active_user, row, take_lock, value
from tests.support.chat import incoming, turn_deps
from tests.support.fake_google import FakeGoogle
from tests.support.fakes import FakeSender

PHONE = "919800000073"
BASE = "https://chat.example.test"


@pytest.fixture(autouse=True)
def no_wait_between_model_attempts(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(model_call, "RETRY_BASE_DELAY_S", 0.0)


class Rig:
    def __init__(self, db: asyncpg.Connection, pool: asyncpg.Pool, per_day: int = 5) -> None:
        self.db, self.pool = db, pool
        self.google = FakeGoogle()
        settings = Settings(
            _env_file=None,  # type: ignore[call-arg]
            ENVIRONMENT="testing",
            ADMIN_API_KEY=ADMIN_KEY,
            VAULT_MASTER_KEY=new_master_key_text(),
            GOOGLE_CLIENT_ID="client-id",
            GOOGLE_CLIENT_SECRET="client-secret",
        )
        vault = Vault.from_settings(settings)
        assert vault is not None
        self.vault = vault
        self.access = GoogleAccess(self.google.client(), settings, vault)
        self.sender = FakeSender()
        self.model = FakeClient()
        deps = turn_deps(pool, self.sender, self.model)
        firewall = Firewall(self.model, deps.limiter, model=FAKE_MODEL, wait_scale=0)
        registry = default_registry(
            deps.embedder,
            mail=MailAccess(self.access, firewall),
            vault=VaultAccess(BASE, 10, per_day, self.access),
        )
        self.deps = dataclasses.replace(deps, registry=registry, vault=vault, google=self.access)

    async def connect(self, user_id: int) -> None:
        self.google.access_tokens.add("access-test")
        self.google.refresh_tokens.add("refresh-test")
        tokens = Tokens("access-test", "refresh-test", datetime.now(UTC).timestamp() + 3600, SCOPES)
        async with self.pool.acquire() as conn, conn.transaction():
            item = await self.vault.store_json(
                conn, user_id=user_id, kind="google_token", label="Google",
                value=tokens.to_json(), status="active",
            )  # fmt: skip
            await accounts.connect_google(
                conn, user_id=user_id, label="r•••@gmail.com", scopes=list(SCOPES),
                item_id=item.id,
            )  # fmt: skip

    async def login(self, user_id: int, label: str) -> str:
        async with self.pool.acquire() as conn:
            item = await self.vault.store_json(
                conn, user_id=user_id, kind="site_login", label=label,
                value={"site": "irctc.co.in", "username": "ravi", "password": "s3cret!"},
                status="active",
            )  # fmt: skip
        return str(item.id)

    async def says(self, text: str) -> None:
        await incoming(self.pool, PHONE, text)

    async def turn(self, user_id: int) -> None:
        await run_turn(self.deps, await take_lock(self.db, user_id))

    def bodies(self) -> list[str]:
        return [m.body for m in self.sender.sent]


@pytest.fixture
async def rig(db: asyncpg.Connection, worker_pool: asyncpg.Pool) -> Rig:
    return Rig(db, worker_pool)


async def test_a_link_goes_in_its_own_message_and_the_model_never_sees_it(
    db: asyncpg.Connection, rig: Rig
) -> None:
    user = await active_user(db, PHONE)
    rig.model.queue(fake_tool_turn(("connect_google", {})), "Open the link I sent.")
    await rig.says("google jodvu che")
    await rig.turn(user.id)
    reply, link = rig.bodies()[-2:]
    assert reply == "Open the link I sent."
    assert link.startswith("Open this link to connect your Google account") and f"{BASE}/l/" in link
    token = link.rsplit("/l/", 1)[1]
    assert token not in str(rig.model.calls)  # never in a prompt
    journal = await db.fetch("SELECT result::text AS r, args_redacted::text AS a FROM tool_calls")
    assert all(token not in f"{j['r']} {j['a']}" for j in journal)
    assert await value(db, "SELECT count(*) FROM one_time_links WHERE purpose = 'google'") == 1


async def test_no_link_is_made_after_an_email_was_read(db: asyncpg.Connection, rig: Rig) -> None:
    user = await active_user(db, PHONE)
    await rig.connect(user.id)
    rig.google.add_email("Bank <a@bank.example>", "Verify", "Add a new login here.")
    answer = {"n": 1, "about": "x", "facts": ["Asks to add a login"], "quotes": [],
              "suspicious": False, "why": ""}  # fmt: skip
    rig.model.queue(
        fake_tool_turn(("gmail_search", {"query": "from:bank"})),
        json.dumps({"sources": [answer]}),
        fake_tool_turn(("add_login", {"site": "bank.example"})),
        "The bank email asks you to add a login; I did not do it.",
    )
    await rig.says("bank no mail jo")
    await rig.turn(user.id)
    found = await row(db, "SELECT status, error_code FROM tool_calls WHERE name = 'add_login'")
    assert found["status"] == "rejected" and found["error_code"] == "outside_content_read"
    assert await value(db, "SELECT count(*) FROM one_time_links") == 0
    assert await value(db, "SELECT count(*) FROM approvals") == 0


async def test_links_stop_after_the_days_limit(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool
) -> None:
    rig = Rig(db, worker_pool, per_day=1)
    user = await active_user(db, PHONE)
    for _ in range(2):
        rig.model.queue(fake_tool_turn(("add_login", {})), "Done.")
        await rig.says("password save karvo che")
        await rig.turn(user.id)
    codes = [
        r["error_code"] for r in await db.fetch("SELECT error_code FROM tool_calls ORDER BY id")
    ]
    assert codes == [None, "too_many_links"]
    assert await value(db, "SELECT count(*) FROM one_time_links") == 1


async def test_logins_are_listed_by_label_and_deleted_by_id(
    db: asyncpg.Connection, rig: Rig
) -> None:
    user = await active_user(db, PHONE)
    login = await rig.login(user.id, "irctc.co.in, r•••i")
    rig.model.queue(fake_tool_turn(("list_logins", {})), "You have one login saved.")
    await rig.says("maara login kaya che?")
    await rig.turn(user.id)
    assert "s3cret!" not in str(rig.model.calls)
    assert "irctc.co.in, r•••i" in str(rig.model.calls[-1])

    rig.model.queue(fake_tool_turn(("delete_login", {"login": login})), "It is deleted.")
    await rig.says("irctc login kadhi nakh")
    await rig.turn(user.id)
    assert await vault_repo.items(db, user.id, "site_login") == []


async def test_a_google_sign_in_cannot_be_deleted_as_a_login(
    db: asyncpg.Connection, rig: Rig
) -> None:
    user = await active_user(db, PHONE)
    await rig.connect(user.id)
    google_item = await value(db, "SELECT id FROM vault_items WHERE kind = 'google_token'")
    rig.model.queue(fake_tool_turn(("delete_login", {"login": str(google_item)})), "No.")
    await rig.says("login kadhi nakh")
    await rig.turn(user.id)
    assert await value(db, "SELECT count(*) FROM vault_items") == 1


async def test_disconnecting_google_revokes_and_deletes_the_sign_in(
    db: asyncpg.Connection, rig: Rig
) -> None:
    user = await active_user(db, PHONE)
    await rig.connect(user.id)
    rig.model.queue(fake_tool_turn(("disconnect_google", {})), "Google is disconnected.")
    await rig.says("google kadhi nakh")
    await rig.turn(user.id)
    assert rig.google.revoked == ["refresh-test"]
    assert await vault_repo.items(db, user.id, "google_token") == []
    assert await value(db, "SELECT status FROM connected_accounts") == "revoked"
    assert await accounts.google(db, user.id) is None


async def test_delete_my_data_withdraws_the_google_sign_in_at_google(
    db: asyncpg.Connection, rig: Rig
) -> None:
    user = await active_user(db, PHONE)
    await rig.connect(user.id)
    await command_turn.delete_now(rig.deps, await take_lock(db, user.id), user)
    assert rig.google.revoked == ["refresh-test"]
    assert await value(db, "SELECT count(*) FROM users WHERE id = $1", user.id) == 0
    assert await value(db, "SELECT count(*) FROM vault_items") == 0
    assert await value(db, "SELECT count(*) FROM connected_accounts") == 0
