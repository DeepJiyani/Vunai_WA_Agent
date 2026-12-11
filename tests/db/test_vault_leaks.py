"""No secret leaves the vault (Phase 7, gate G1).

A user with a saved login and a Google sign-in uses the Calendar, Gmail and vault tools,
and a task waits for a code. Then every row of every table (as a dump would show it,
bytea as hex), every prompt the model was sent and every log line are searched for the
password, the tokens, the code and the master key.
"""

import dataclasses
import json
import logging
from datetime import UTC, datetime, timedelta

import asyncpg
import pytest

from app.agent.firewall import Firewall
from app.agent.registry import Registry
from app.agent.tools import default_registry
from app.agent.tools.calendar import CalendarAccess
from app.agent.tools.gmail import MailAccess
from app.agent.tools.vault import VaultAccess
from app.core.config import Settings
from app.db.repos import accounts
from app.integrations.fake_client import FAKE_MODEL, FakeClient, fake_tool_turn
from app.vault.crypto import new_master_key_text
from app.vault.google import GoogleAccess
from app.vault.google_oauth import SCOPES, Tokens
from app.vault.service import Vault
from app.worker import model_call
from app.worker.turn import run_turn
from tests.conftest import ADMIN_KEY
from tests.db.helpers import active_user, take_lock
from tests.support.chat import incoming, turn_deps
from tests.support.fake_google import FakeGoogle
from tests.support.fakes import FakeSender

PHONE = "919800000074"
PASSWORD = "Tr41n-Leak-Pass!"
ACCESS = "ya29.LEAK-access-token"
REFRESH = "1//LEAK-refresh-token"
CODE = "583920"
CLIENT_SECRET = "GOCSPX-leak-client-secret"
SOON = (datetime.now(UTC) + timedelta(days=30)).strftime("%Y-%m-%d")


@pytest.fixture(autouse=True)
def no_wait_between_model_attempts(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(model_call, "RETRY_BASE_DELAY_S", 0.0)


async def every_row(db: asyncpg.Connection) -> str:
    """The schema's data as text, as a dump holds it (bytea as hex)."""
    tables = await db.fetch(
        "SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
        "WHERE n.nspname = current_schema() AND c.relkind = 'r'"
    )
    parts = []
    for t in tables:
        rows = await db.fetch(f'SELECT row_to_json(x)::text AS r FROM "{t["relname"]}" x')
        parts += [r["r"] for r in rows]
    return "\n".join(parts)


async def test_no_secret_reaches_a_table_a_prompt_or_a_log(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    master = new_master_key_text()
    google = FakeGoogle()
    settings = Settings(
        _env_file=None,  # type: ignore[call-arg]
        ENVIRONMENT="testing",
        ADMIN_API_KEY=ADMIN_KEY,
        VAULT_MASTER_KEY=master,
        GOOGLE_CLIENT_ID="client-id",
        GOOGLE_CLIENT_SECRET=CLIENT_SECRET,
    )
    vault = Vault.from_settings(settings)
    assert vault is not None
    access = GoogleAccess(google.client(), settings, vault)
    sender, model = FakeSender(), FakeClient()
    deps = turn_deps(worker_pool, sender, model)
    firewall = Firewall(model, deps.limiter, model=FAKE_MODEL, wait_scale=0)
    tools = default_registry(
        deps.embedder,
        calendar=CalendarAccess(access, 30),
        mail=MailAccess(access, firewall),
        vault=VaultAccess("https://chat.example.test", 10, 5, access),
    ).tools
    from tests.db.test_tasks import CREATE  # a task that will wait for a code

    deps = dataclasses.replace(deps, registry=Registry(tools), vault=vault, google=access)
    user = await active_user(db, PHONE)

    google.access_tokens.add(ACCESS)
    google.refresh_tokens.add(REFRESH)
    stale = Tokens(ACCESS, REFRESH, datetime.now(UTC).timestamp() - 10, SCOPES)  # refreshed on use
    async with worker_pool.acquire() as conn, conn.transaction():
        item = await vault.store_json(
            conn, user_id=user.id, kind="google_token", label="Google",
            value=stale.to_json(), status="active",
        )  # fmt: skip
        await accounts.connect_google(
            conn, user_id=user.id, label="r•••@gmail.com", scopes=list(SCOPES), item_id=item.id
        )
        await vault.store_json(
            conn, user_id=user.id, kind="site_login", label="irctc.co.in, r•••i",
            value={"site": "irctc.co.in", "username": "ravi", "password": PASSWORD},
            status="active",
        )  # fmt: skip
    google.add_email("Bank <a@bank.example>", "OTP", "Your one-time password is 771100.")
    google.add_event("Lunch", f"{SOON}T13:00:00+05:30", f"{SOON}T14:00:00+05:30")

    async def turn(text: str) -> None:
        await incoming(worker_pool, PHONE, text, vault=vault)
        await run_turn(deps, await take_lock(db, user.id))

    reading = {"n": 1, "about": "OTP mail", "facts": ["A bank sent a one-time password"],
               "quotes": [], "suspicious": False, "why": ""}  # fmt: skip
    model.queue(
        fake_tool_turn(("list_logins", {})),
        fake_tool_turn(("calendar_list", {"start_date": SOON})),
        fake_tool_turn(("gmail_search", {"query": "from:bank"})),
        json.dumps({"sources": [reading]}),
        "You have one login, lunch that day and a bank email.",
    )
    await turn("maara login, calendar ane bank mail batav")
    model.queue(fake_tool_turn(("add_login", {})), "Open the link I sent.")
    await turn("navo password save karvo che")
    model.queue(
        fake_tool_turn(CREATE),
        fake_tool_turn(("ask_user", {"task": 1, "question": "Send the code", "kind": "code"})),
        "Please send the code you get.",
    )
    await turn("login kari aap")
    await incoming(worker_pool, PHONE, CODE, vault=vault)
    await run_turn(deps, await take_lock(db, user.id))

    issued = google.access_tokens - {ACCESS}  # the refresh gave a new access token
    assert issued, "the stale token was refreshed"
    secrets = [PASSWORD, ACCESS, REFRESH, CODE, CLIENT_SECRET, master, *issued]

    dump = await every_row(db)
    prompts = "\n".join(str(c) for c in model.calls)
    logs = "\n".join(f"{r.getMessage()} {r.args}" for r in caplog.records)
    for secret in secrets:
        assert secret not in dump, "a secret is readable in a table"
        assert secret.encode().hex() not in dump, "a secret is in a bytea column unsealed"
        assert secret not in prompts, "a secret was sent to the model"
        assert secret not in logs, "a secret is in the logs"
    assert "irctc.co.in, r•••i" in prompts  # the label did reach the model: the test saw it
    assert '"answer":"[otp]"' in dump.replace(" ", "")  # the code was taken and sealed
    assert "chat.example.test/l/" in dump  # the link went out (a used-once, 10-minute link)
