"""A worker that dies after Google acted but before the journal knew (Phase 7, G5).

The turn is cut short in-process right after the Calendar or Gmail call returns, as a
power cut would leave it: the journal still shows the call as started. The next turn
resumes the run, asks the tool what became of the call, and never does it twice.
"""

import dataclasses
from datetime import UTC, datetime, timedelta
from typing import Any

import asyncpg
import pytest

from app.agent.firewall import Firewall
from app.agent.tools import default_registry
from app.agent.tools.calendar import CalendarAccess
from app.agent.tools.gmail import MailAccess
from app.core.config import Settings
from app.db.repos import accounts
from app.google.calendar import Calendar
from app.google.gmail import Gmail
from app.integrations.fake_client import FAKE_MODEL, FakeClient, fake_tool_turn
from app.vault.crypto import new_master_key_text
from app.vault.google import GoogleAccess
from app.vault.google_oauth import SCOPES, Tokens
from app.vault.service import Vault
from app.worker import model_call
from app.worker.turn import run_turn
from tests.conftest import ADMIN_KEY
from tests.db.helpers import active_user, take_lock, value
from tests.support.chat import incoming, turn_deps
from tests.support.fake_google import FakeGoogle
from tests.support.fakes import FakeSender

PHONE = "919800000075"
SOON = (datetime.now(UTC) + timedelta(days=30)).strftime("%Y-%m-%d")


class PowerCut(BaseException):
    """Not an Exception: nothing in the worker catches it, as nothing survives a crash."""


@pytest.fixture(autouse=True)
def no_wait_between_model_attempts(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(model_call, "RETRY_BASE_DELAY_S", 0.0)


class Rig:
    def __init__(self, db: asyncpg.Connection, pool: asyncpg.Pool) -> None:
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
            calendar=CalendarAccess(self.access, 30),
            mail=MailAccess(self.access, firewall),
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

    async def turn(self, user_id: int) -> None:
        await run_turn(self.deps, await take_lock(self.db, user_id))


def cut_after(monkeypatch: pytest.MonkeyPatch, cls: type, method: str) -> None:
    """The next call of ``cls.method`` acts at Google, then the power goes."""
    original = getattr(cls, method)

    async def acts_then_dies(self: Any, *args: Any, **kwargs: Any) -> Any:
        await original(self, *args, **kwargs)
        monkeypatch.setattr(cls, method, original)  # the restarted worker has no cut
        raise PowerCut

    monkeypatch.setattr(cls, method, acts_then_dies)


async def crash_then_resume(rig: Rig, user_id: int, text: str) -> None:
    await incoming(rig.pool, PHONE, text)
    with pytest.raises(PowerCut):
        await rig.turn(user_id)
    rig.model.queue("Done.")  # the resumed run's reply
    await rig.turn(user_id)


async def test_an_event_created_before_a_crash_is_found_not_made_again(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool, monkeypatch: pytest.MonkeyPatch
) -> None:
    rig = Rig(db, worker_pool)
    user = await active_user(db, PHONE)
    await rig.connect(user.id)
    cut_after(monkeypatch, Calendar, "create")
    rig.model.queue(
        fake_tool_turn(("calendar_create", {"title": "Dentist", "start": f"{SOON} 17:00"}))
    )
    await crash_then_resume(rig, user.id, "dentist add kar")

    assert [e["summary"] for e in rig.google.events.values()] == ["Dentist"]
    assert await value(db, "SELECT status FROM tool_calls WHERE name = 'calendar_create'") == "done"
    assert await value(db, "SELECT count(*) FROM undo_actions") == 1
    assert [m.body for m in rig.sender.sent].count("Done.") == 1


async def test_a_draft_saved_before_a_crash_is_found_not_saved_again(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool, monkeypatch: pytest.MonkeyPatch
) -> None:
    rig = Rig(db, worker_pool)
    user = await active_user(db, PHONE)
    await rig.connect(user.id)
    cut_after(monkeypatch, Gmail, "draft")
    draft = {"to": "priya@example.com", "subject": "Hi", "body": "Hello"}
    rig.model.queue(fake_tool_turn(("gmail_draft", draft)))
    await crash_then_resume(rig, user.id, "priya@example.com mate draft banav")

    assert len(rig.google.drafts) == 1
    assert await value(db, "SELECT status FROM tool_calls WHERE name = 'gmail_draft'") == "done"


async def test_a_create_that_never_reached_google_runs_after_the_crash(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool, monkeypatch: pytest.MonkeyPatch
) -> None:
    rig = Rig(db, worker_pool)
    user = await active_user(db, PHONE)
    await rig.connect(user.id)
    original = Calendar.create

    async def dies_first(self: Any, *args: Any, **kwargs: Any) -> Any:
        monkeypatch.setattr(Calendar, "create", original)
        raise PowerCut

    monkeypatch.setattr(Calendar, "create", dies_first)
    rig.model.queue(
        fake_tool_turn(("calendar_create", {"title": "Dentist", "start": f"{SOON} 17:00"}))
    )
    await crash_then_resume(rig, user.id, "dentist add kar")
    assert [e["summary"] for e in rig.google.events.values()] == ["Dentist"]
