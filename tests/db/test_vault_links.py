"""One-time links, their pages, Google sign-in and the WhatsApp confirmation (Phase 7)."""

import dataclasses
import json
import re
from collections.abc import AsyncGenerator
from urllib.parse import parse_qs, urlsplit

import asyncpg
import pytest
from httpx import ASGITransport, AsyncClient

from app.bootstrap import build_services, close_services
from app.core.config import Settings
from app.db.repos import accounts, events
from app.db.repos import vault as vault_repo
from app.integrations.fake_client import FakeClient
from app.main import create_app
from app.vault import links
from app.vault.confirm import EXPIRE_EVENT, EXPIRE_JOB
from app.vault.crypto import new_master_key_text
from app.vault.google import GoogleAccess, NotConnected
from app.vault.google_oauth import Tokens
from app.vault.links import TooManyLinks
from app.vault.service import Vault
from app.worker.turn import TurnDeps, run_turn
from tests.conftest import ADMIN_KEY
from tests.db.helpers import active_user, take_lock, value
from tests.support.chat import incoming, turn_deps
from tests.support.fake_google import FakeGoogle
from tests.support.fakes import FakeSender

PHONE = "919812345678"
BASE = "https://chat.example.test"


@pytest.fixture
def google() -> FakeGoogle:
    return FakeGoogle()


@pytest.fixture
def settings() -> Settings:
    return Settings(
        _env_file=None,  # type: ignore[call-arg]
        ENVIRONMENT="testing",
        ADMIN_API_KEY=ADMIN_KEY,
        PUBLIC_BASE_URL=BASE,
        VAULT_MASTER_KEY=new_master_key_text(),
        GOOGLE_CLIENT_ID="client-id",
        GOOGLE_CLIENT_SECRET="client-secret",
    )


@pytest.fixture
def vault(settings: Settings) -> Vault:
    found = Vault.from_settings(settings)
    assert found is not None
    return found


@pytest.fixture
async def client(
    settings: Settings, google: FakeGoogle, db_pool: asyncpg.Pool
) -> AsyncGenerator[AsyncClient, None]:
    app = create_app(settings)
    app.state.services = build_services(settings, http=google.client())
    app.state.pool = db_pool
    async with AsyncClient(transport=ASGITransport(app=app), base_url=BASE) as c:
        yield c
    await close_services(app.state.services)


@dataclasses.dataclass
class Worker:
    db: asyncpg.Connection
    deps: TurnDeps
    sender: FakeSender

    async def turn(self, user_id: int) -> None:
        await run_turn(self.deps, await take_lock(self.db, user_id))

    async def press(self, button: str) -> None:
        await incoming(self.deps.pool, PHONE, "x", type="interactive", details={"reply_id": button})

    def last(self) -> str:
        return self.sender.sent[-1].body


@pytest.fixture
def worker(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool, settings: Settings, vault: Vault,
    google: FakeGoogle,
) -> Worker:  # fmt: skip
    sender = FakeSender()
    deps = dataclasses.replace(
        turn_deps(worker_pool, sender, FakeClient()),
        vault=vault,
        google=GoogleAccess(google.client(), settings, vault),
    )
    return Worker(db, deps, sender)


async def new_link(db: asyncpg.Connection, user_id: int, purpose: str = "login") -> str:
    made = await links.make(
        db, user_id=user_id, purpose=purpose, language="gu",  # type: ignore[arg-type]
        base_url=BASE, minutes=10, per_day=5,
    )  # fmt: skip
    return urlsplit(made.url).path


# --- the pages ---


async def test_opening_a_link_shows_the_page_and_uses_nothing(
    db: asyncpg.Connection, client: AsyncClient
) -> None:
    user = await active_user(db, PHONE)
    path = await new_link(db, user.id)
    for _ in range(2):  # a link preview, then the user
        page = await client.get(path)
        assert page.status_code == 200
        assert "+91 98•••••678" in page.text and PHONE not in page.text
        assert page.headers["cache-control"] == "no-store"
        assert page.headers["x-frame-options"] == "DENY"
        assert "noindex" in page.headers["x-robots-tag"]
        assert "<script" not in page.text
    assert await value(db, "SELECT used_at FROM one_time_links") is None
    assert path.removeprefix("/l/") not in str(await db.fetch("SELECT * FROM one_time_links"))


async def test_a_saved_login_is_sealed_pending_and_the_link_works_once(
    db: asyncpg.Connection, client: AsyncClient, vault: Vault
) -> None:
    user = await active_user(db, PHONE)
    path = await new_link(db, user.id)
    form = {"site": "https://www.irctc.co.in/login", "username": "ravi.shah", "password": "S3cret!"}
    done = await client.post(path, data=form)
    assert done.status_code == 200 and "WhatsApp" in done.text
    item = (await vault_repo.items(db, user.id, "site_login"))[0]
    assert item.status == "pending" and item.label == "irctc.co.in, r•••h"
    assert b"S3cret!" not in item.sealed
    stored = await vault.read_json(db, user_id=user.id, item_id=item.id, tool="t")
    assert stored == {"site": "irctc.co.in", "username": "ravi.shah", "password": "S3cret!"}
    assert await value(db, "SELECT kind FROM events WHERE user_id = $1", user.id) == "vault_confirm"
    assert await value(db, "SELECT count(*) FROM jobs WHERE kind = $1", EXPIRE_JOB) == 1

    again = await client.post(path, data=form)
    assert again.status_code == 410
    assert (await client.get(path)).status_code == 410
    assert len(await vault_repo.items(db, user.id, "site_login")) == 1


@pytest.mark.parametrize("case", ["unknown", "expired"])
async def test_an_unknown_or_expired_link_does_nothing(
    db: asyncpg.Connection, client: AsyncClient, case: str
) -> None:
    user = await active_user(db, PHONE)
    path = await new_link(db, user.id)
    if case == "unknown":
        path = "/l/" + "x" * 43
    else:
        await db.execute("UPDATE one_time_links SET expires_at = now() - interval '1 second'")
    assert (await client.get(path)).status_code == 410
    form = {"site": "irctc.co.in", "username": "a", "password": "b"}
    assert (await client.post(path, data=form)).status_code == 410
    assert await value(db, "SELECT count(*) FROM vault_items") == 0


async def test_an_incomplete_form_keeps_the_link(
    db: asyncpg.Connection, client: AsyncClient
) -> None:
    user = await active_user(db, PHONE)
    path = await new_link(db, user.id)
    bad = await client.post(path, data={"site": "not a site", "username": "a", "password": "b"})
    assert bad.status_code == 400 and "b" not in re.findall(r'value="([^"]*)"', bad.text)
    assert await value(db, "SELECT used_at FROM one_time_links") is None


async def test_links_are_limited_per_day(db: asyncpg.Connection) -> None:
    user = await active_user(db, PHONE)
    for _ in range(5):
        await new_link(db, user.id)
    with pytest.raises(TooManyLinks):
        await new_link(db, user.id)


# --- Google ---


async def sign_in(db: asyncpg.Connection, client: AsyncClient, google: FakeGoogle, user_id: int):
    path = await new_link(db, user_id, "google")
    start = await client.post(path)
    assert start.status_code == 303
    target = urlsplit(start.headers["location"])
    query = parse_qs(target.query)
    assert target.netloc == "accounts.google.com"
    assert query["redirect_uri"] == [f"{BASE}/connect/google/callback"]
    assert query["access_type"] == ["offline"] and "gmail.send" in query["scope"][0]
    state = query["state"][0]
    back = await client.get(
        "/connect/google/callback", params={"state": state, "code": google.new_code()}
    )
    return back, state


async def test_a_google_sign_in_is_sealed_and_the_callback_works_once(
    db: asyncpg.Connection, client: AsyncClient, google: FakeGoogle, vault: Vault
) -> None:
    user = await active_user(db, PHONE)
    back, state = await sign_in(db, client, google, user.id)
    assert back.status_code == 200
    item = (await vault_repo.items(db, user.id, "google_token"))[0]
    assert item.status == "pending" and item.label == "r•••@gmail.com"
    tokens = Tokens.from_json(await vault.read_json(db, user_id=user.id, item_id=item.id, tool="t"))
    assert tokens.refresh_token in google.refresh_tokens
    assert tokens.refresh_token.encode() not in item.sealed
    replay = await client.get("/connect/google/callback", params={"state": state, "code": "x"})
    assert replay.status_code == 410


async def test_a_refused_consent_stores_nothing(
    db: asyncpg.Connection, client: AsyncClient
) -> None:
    user = await active_user(db, PHONE)
    path = await new_link(db, user.id, "google")
    state = parse_qs(urlsplit((await client.post(path)).headers["location"]).query)["state"][0]
    page = await client.get(
        "/connect/google/callback", params={"state": state, "error": "access_denied"}
    )
    assert page.status_code == 200
    assert await value(db, "SELECT count(*) FROM vault_items") == 0


# --- the WhatsApp confirmation ---


async def test_yes_connects_google_and_no_removes_a_login(
    db: asyncpg.Connection, client: AsyncClient, google: FakeGoogle, worker: Worker
) -> None:
    user = await active_user(db, PHONE)
    await sign_in(db, client, google, user.id)
    await worker.turn(user.id)
    question = worker.sender.sent[-1]
    assert "r•••@gmail.com" in question.body
    item = (await vault_repo.items(db, user.id, "google_token"))[0]
    assert [b.id for b in question.buttons] == [f"cfm:{item.id}:yes", f"cfm:{item.id}:no"]

    await worker.press(f"cfm:{item.id}:yes")
    await worker.turn(user.id)
    account = await accounts.google(db, user.id)
    assert account is not None and account.status == "active" and account.vault_item_id == item.id
    assert (await vault_repo.get_item(db, user.id, item.id)).status == "active"  # type: ignore[union-attr]
    token = await worker.deps.google.access_token(db, user.id, tool="t")  # type: ignore[union-attr]
    assert token in google.access_tokens

    path = await new_link(db, user.id)
    await client.post(path, data={"site": "irctc.co.in", "username": "r", "password": "p"})
    await worker.turn(user.id)
    login = (await vault_repo.items(db, user.id, "site_login"))[0]
    await worker.press(f"cfm:{login.id}:no")
    await worker.turn(user.id)
    assert await vault_repo.items(db, user.id, "site_login") == []
    await worker.press(f"cfm:{login.id}:yes")  # too late: it is gone
    await worker.turn(user.id)
    assert "not confirmed in time" in worker.last() or "Ask again" in worker.last()


async def test_a_second_sign_in_replaces_the_first_which_is_withdrawn(
    db: asyncpg.Connection, client: AsyncClient, google: FakeGoogle, worker: Worker
) -> None:
    user = await active_user(db, PHONE)
    for _ in range(2):
        await sign_in(db, client, google, user.id)
        await worker.turn(user.id)
        pending = await vault_repo.items(db, user.id, "google_token", status="pending")
        await worker.press(f"cfm:{pending[0].id}:yes")
        await worker.turn(user.id)
    assert len(google.revoked) == 1
    assert len(await vault_repo.items(db, user.id, "google_token")) == 1
    assert await value(db, "SELECT count(*) FROM connected_accounts") == 1


async def test_no_answer_in_time_removes_and_withdraws_the_sign_in(
    db: asyncpg.Connection, client: AsyncClient, google: FakeGoogle, worker: Worker
) -> None:
    user = await active_user(db, PHONE)
    await sign_in(db, client, google, user.id)
    await worker.turn(user.id)
    item = (await vault_repo.items(db, user.id, "google_token"))[0]
    await events.insert(
        db, user_id=user.id, kind=EXPIRE_EVENT, payload={"item_id": str(item.id)},
        dedupe_key="test-expire",
    )  # fmt: skip
    sent = len(worker.sender.sent)
    await worker.turn(user.id)
    assert await vault_repo.items(db, user.id, "google_token") == []
    assert len(google.revoked) == 1 and len(worker.sender.sent) == sent  # nothing said


async def test_an_expired_sign_in_is_marked_and_refused(
    db: asyncpg.Connection, client: AsyncClient, google: FakeGoogle, worker: Worker
) -> None:
    user = await active_user(db, PHONE)
    await sign_in(db, client, google, user.id)
    await worker.turn(user.id)
    item = (await vault_repo.items(db, user.id, "google_token"))[0]
    await worker.press(f"cfm:{item.id}:yes")
    await worker.turn(user.id)
    access = worker.deps.google
    assert access is not None
    tokens = Tokens.from_json(
        await access.vault.read_json(db, user_id=user.id, item_id=item.id, tool="t")
    )
    stale = dataclasses.replace(tokens, expires_at=0)  # near its end: the next call refreshes
    await access.vault.replace(
        db, user_id=user.id, item_id=item.id, value=json.dumps(stale.to_json()).encode()
    )
    fresh = await access.access_token(db, user.id, tool="t")
    assert fresh != tokens.access_token and fresh in google.access_tokens

    google.expired = True  # Google ended the test app's sign-in after 7 days
    await access.vault.replace(
        db, user_id=user.id, item_id=item.id, value=json.dumps(stale.to_json()).encode()
    )
    with pytest.raises(NotConnected) as refused:
        await access.access_token(db, user.id, tool="t")
    assert refused.value.expired
    assert (await accounts.google(db, user.id)).status == "expired"  # type: ignore[union-attr]
    reads = await value(db, "SELECT count(*) FROM vault_reads WHERE item_id = $1", item.id)
    assert reads >= 3


async def test_the_expiry_job_is_on_the_list(db: asyncpg.Connection) -> None:
    from app.scheduler.handlers import handlers

    assert EXPIRE_JOB in handlers(None, retention_days=90)  # type: ignore[arg-type]
