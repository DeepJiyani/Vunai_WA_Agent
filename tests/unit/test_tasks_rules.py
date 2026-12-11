"""Phase 6 rules that need no database: the task state machine, the evidence rule,
frozen arguments, routing IDs, policy, commands, question messages and fixed texts."""

from datetime import UTC, datetime
from typing import Any

import pytest
from pydantic import BaseModel

from app.agent import policy
from app.agent.approvals import args_hash, canonical
from app.agent.registry import Registry, Tool, ToolContext, ToolOutput
from app.db.repos.messages import Inbound
from app.db.repos.tasks import Input, Status, Step
from app.messaging import commands
from app.messaging.content import Content, ListMenu, ListRow
from app.tasks.otp import code_in
from app.tasks.states import LEGAL, IllegalChange, check_change, evidence_problem
from app.tasks.texts import TEXTS
from app.worker.commit import question_content
from app.worker.routing import Route, press_route

STATUSES: list[Status] = [
    "active", "waiting_user", "waiting_time", "waiting_approval", "done", "failed", "cancelled"
]  # fmt: skip


# -- the state machine -------------------------------------------------------------------


@pytest.mark.parametrize("old", STATUSES)
@pytest.mark.parametrize("new", STATUSES)
def test_only_legal_changes_pass(old: Status, new: Status) -> None:
    legal = new in LEGAL[old] or (old == new and bool(LEGAL[old]))
    if legal:
        check_change(old, new)
    else:
        with pytest.raises(IllegalChange):
            check_change(old, new)


def test_an_ended_task_never_moves_again() -> None:
    for end in ("done", "failed", "cancelled"):
        assert LEGAL[end] == frozenset()  # type: ignore[index]


def test_completion_needs_evidence_and_no_open_step() -> None:
    done = [Step(1, "search", "done", "x"), Step(2, "compare", "skipped", "not needed")]
    assert evidence_problem(["https://a.example 11,950 on 12 Dec"], done) is None
    assert evidence_problem([], done) is not None
    assert evidence_problem(["  "], done) is not None
    open_step = [*done, Step(3, "tell", "open", None)]
    problem = evidence_problem(["the user said yes"], open_step)
    assert problem is not None and "3" in problem


# -- frozen arguments ----------------------------------------------------------------------


def test_canonical_json_ignores_key_order_and_keeps_unicode() -> None:
    a = {"text": "દવા લેવી", "at": "2026-12-12 08:00", "n": 1.5}
    b = {"n": 1.5, "at": "2026-12-12 08:00", "text": "દવા લેવી"}
    assert canonical(a) == canonical(b)
    assert "દવા" in canonical(a)
    assert args_hash(a) == args_hash(b)
    assert args_hash(a) != args_hash({**a, "n": 1.50001})


# -- routing IDs -----------------------------------------------------------------------------


def _press(button: str) -> Inbound:
    return Inbound(
        id=1,
        wa_message_id="w",
        type="interactive",
        text="x",
        reply_to_wa_id=None,
        sent_at=datetime.now(UTC),
        payload={"reply_id": button},
    )


def test_presses_are_routed_by_their_id() -> None:
    assert press_route(_press("apv:12:ok")) == Route("approval", 12, approve=True)
    assert press_route(_press("apv:12:no")) == Route("approval", 12, approve=False)
    assert press_route(_press("ask:5:2")) == Route("choice", 5, "2")
    assert press_route(_press("apv:x:ok")) == Route("stale")
    assert press_route(_press("rem:3:done")) is None  # the reminders' own


# -- policy and the registry ------------------------------------------------------------------


class _Args(BaseModel):
    text: str = ""


def _tool(risk: str, transactional: bool) -> Tool[Any]:
    class T(Tool[_Args]):
        name = "t"
        description = "t"
        args = _Args

        async def apply(self, conn: Any, ctx: ToolContext, args: _Args) -> ToolOutput:
            return ToolOutput({})

        async def run(self, ctx: ToolContext, args: _Args) -> ToolOutput:
            return ToolOutput({})

        async def find_by_key(self, ctx: ToolContext, key: Any) -> ToolOutput | None:
            return None

    T.risk = risk  # type: ignore[assignment]
    T.transactional = transactional
    return T()


def test_a_note_runs_after_web_content_and_a_write_asks_for_approval() -> None:
    note, write = _tool("NOTE", True), _tool("WRITE", True)
    assert policy.check(note, tainted=True, approvals=True).allowed
    assert policy.check(write, tainted=True, approvals=True).approval
    assert policy.check(write, tainted=True).code == "outside_content_read"
    assert policy.check(write, tainted=False, approvals=True).allowed
    irreversible = _tool("IRREVERSIBLE", False)
    assert policy.check(irreversible, approvals=True).approval
    assert policy.check(irreversible).code == "needs_approval_unavailable"


def test_a_note_must_be_transactional() -> None:
    with pytest.raises(ValueError, match="NOTE"):
        Registry([_tool("NOTE", False)])
    Registry([_tool("NOTE", True)])


def test_the_default_summary_names_the_tool_and_its_arguments() -> None:
    tool = _tool("WRITE", True)
    assert tool.summary(_Args(text="hi"), "Asia/Kolkata") == "t (text: hi)"


# -- commands -----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "said", ["STOP ALL", "stop all tasks", "Badhu bandh karo", "sab band karo!", "બધું બંધ કરો"]
)
def test_stop_all_is_its_own_command(said: str) -> None:
    assert commands.detect(said) == "stop_all"


@pytest.mark.parametrize("said", ["stop", "STOP", "band karo"])
def test_stop_is_still_the_privacy_stop(said: str) -> None:
    assert commands.detect(said) == "stop"


# -- questions ------------------------------------------------------------------------------------


def _input(options: list[str] | None) -> Input:
    now = datetime.now(UTC)
    return Input(7, 1, 3, "choice", "Which?", options, None, "waiting", None, now, now)


def test_up_to_three_short_options_are_buttons() -> None:
    content = question_content(_input(["Taj", "Oberoi", "Leela"]), "en")
    assert [b.id for b in content.buttons] == ["ask:7:0", "ask:7:1", "ask:7:2"]
    assert content.menu is None


def test_more_or_longer_options_are_a_list() -> None:
    options = [f"Hotel number {n} near the lake" for n in range(5)]
    content = question_content(_input(options), "gu")
    assert content.menu is not None and not content.buttons
    assert [r.id for r in content.menu.rows] == [f"ask:7:{n}" for n in range(5)]
    assert all(len(r.title) <= 24 for r in content.menu.rows)
    assert Content.from_json(content.to_json()) == content


def test_a_list_has_one_to_ten_rows() -> None:
    with pytest.raises(ValueError):
        ListMenu("Choose", ())
    with pytest.raises(ValueError):
        ListMenu("Choose", tuple(ListRow(str(n), "x") for n in range(11)))


# -- codes and fixed texts -------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("said", "code"),
    [("482913", "482913"), (" 1234 ", "1234"), ("12345678", "12345678"), ("123", None),
     ("123456789", None), ("code 1234", None), ("12 34", None)],
)  # fmt: skip
def test_only_a_bare_code_counts(said: str, code: str | None) -> None:
    assert code_in(said) == code


def test_every_fixed_text_is_in_three_languages_and_buttons_fit() -> None:
    for key, by_language in TEXTS.items():
        assert set(by_language) == {"en", "gu", "hi"}, key
    for key in ("button_approve", "button_cancel", "list_button"):
        assert all(len(t) <= 20 for t in TEXTS[key].values()), key  # type: ignore[index]
