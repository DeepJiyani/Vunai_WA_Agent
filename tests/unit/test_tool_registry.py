"""U3 and U4: the registry, the policy and the ``current_time`` tool."""

from datetime import datetime
from typing import Any, cast
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

import asyncpg
import pytest
from pydantic import BaseModel, Field, ValidationError

from app.agent import policy
from app.agent.registry import (
    NoArgs,
    Registry,
    Tool,
    ToolContext,
    ToolOutput,
    invalid_arguments,
)
from app.agent.tools.clock import CurrentTime
from app.db.pool import Connection


class NoteArgs(BaseModel):
    text: str = Field(description="The note", max_length=20)
    importance: int = Field(default=3, ge=1, le=5)


class ReadNote(Tool[NoteArgs]):
    name = "read_note"
    description = "Reads a note."
    args = NoteArgs
    risk = "READ"

    async def run(self, ctx: ToolContext, args: NoteArgs) -> ToolOutput:
        return ToolOutput(payload={"text": args.text})


class SaveNote(Tool[NoteArgs]):
    name = "save_note"
    description = "Saves a note."
    args = NoteArgs
    risk = "WRITE"
    transactional = True

    async def apply(self, conn: Connection, ctx: ToolContext, args: NoteArgs) -> ToolOutput:
        return ToolOutput(payload={"saved": True})


class SendMoney(Tool[NoArgs]):
    name = "send_money"
    description = "Sends money."
    args = NoArgs
    risk = "IRREVERSIBLE"

    async def run(self, ctx: ToolContext, args: NoArgs) -> ToolOutput:
        return ToolOutput(payload={})


def _variant(base: type[Tool[Any]], **attrs: Any) -> Tool[Any]:
    return cast(type[Tool[Any]], type("Variant", (base,), attrs))()


def test_specs_come_from_the_argument_model() -> None:
    registry = Registry([ReadNote(), SaveNote()])
    specs = registry.specs()
    assert [s.name for s in specs] == ["read_note", "save_note"]
    params = specs[0].parameters
    assert params["type"] == "object"
    assert params["required"] == ["text"]
    assert params["properties"]["text"] == {
        "description": "The note",
        "maxLength": 20,
        "type": "string",
    }
    assert "title" not in params
    assert "title" not in params["properties"]["importance"]


def test_a_tool_without_arguments_has_an_empty_object() -> None:
    spec = Registry([CurrentTime()]).specs()[0]
    assert spec.parameters == {"properties": {}, "type": "object"}


def test_get_and_names() -> None:
    registry = Registry([ReadNote()])
    assert registry.get("read_note") is not None
    assert registry.get("nope") is None
    assert registry.names == ["read_note"]


def test_parse_checks_the_arguments() -> None:
    tool = ReadNote()
    parsed = Registry.parse(tool, {"text": "hi"})
    assert parsed == NoteArgs(text="hi", importance=3)
    with pytest.raises(ValidationError) as caught:
        Registry.parse(tool, {"text": "x" * 30, "importance": 9})
    message = invalid_arguments(caught.value)
    assert message.startswith("text: ")
    assert "importance: " in message


def test_missing_arguments_are_named() -> None:
    with pytest.raises(ValidationError) as caught:
        Registry.parse(ReadNote(), {})
    assert invalid_arguments(caught.value) == "text: Field required"


@pytest.mark.parametrize(
    ("base", "attrs", "problem"),
    [
        (ReadNote, {"name": "Read-Note"}, "lower case"),
        (ReadNote, {"description": "  "}, "description"),
        (ReadNote, {"timeout_s": 31.0}, "timeout"),
        (ReadNote, {"timeout_s": 0.0}, "timeout"),
        (SaveNote, {"risk": "READ"}, "transactional"),
        (ReadNote, {"transactional": True, "risk": "WRITE"}, "transactional"),
        (ReadNote, {"risk": "WRITE"}, "find_by_key"),
    ],
)
def test_a_bad_tool_is_refused(base: type[Tool[Any]], attrs: dict[str, Any], problem: str) -> None:
    with pytest.raises(ValueError, match=problem):
        Registry([_variant(base, **attrs)])


def test_a_tool_needs_run_or_apply() -> None:
    class Nothing(Tool[NoArgs]):
        name = "nothing"
        description = "Does nothing."
        args = NoArgs
        risk = "READ"

    with pytest.raises(ValueError, match="needs run"):
        Registry([Nothing()])


def test_an_outside_write_with_find_by_key_is_accepted() -> None:
    async def find_by_key(self: Tool[Any], ctx: ToolContext, key: UUID) -> ToolOutput | None:
        return None

    tool = _variant(ReadNote, name="outside_write", risk="WRITE", find_by_key=find_by_key)
    assert Registry([tool]).names == ["outside_write"]


def test_two_tools_with_one_name_are_refused() -> None:
    with pytest.raises(ValueError, match="two tools"):
        Registry([ReadNote(), ReadNote()])


def test_redaction_keeps_nothing_by_default() -> None:
    assert ReadNote().redact(NoteArgs(text="secret")) == {}


def test_policy_runs_read_and_write() -> None:
    assert policy.check(ReadNote()).allowed
    assert policy.check(SaveNote()).allowed


def test_policy_refuses_irreversible() -> None:
    verdict = policy.check(SendMoney())
    assert not verdict.allowed
    assert verdict.code == "needs_approval_unavailable"
    assert verdict.detail


async def test_current_time_in_the_users_zone() -> None:
    zone = "Asia/Kolkata"
    ctx = ToolContext(
        pool=cast(asyncpg.Pool, None),
        user_id=1,
        session_id=None,
        key=uuid4(),
        now=datetime(2026, 12, 14, 9, 5, tzinfo=ZoneInfo(zone)),
        timezone=zone,
    )
    out = await CurrentTime().run(ctx, NoArgs())
    assert out.payload == {
        "date": "Monday, 14 December 2026",
        "time": "09:05",
        "time_12h": "9:05 AM",
        "timezone": zone,
    }
    assert out.checkable == ("09:05", "9:05 AM", "Monday, 14 December 2026")
    assert out.digest_line is None
    assert policy.check(CurrentTime()).allowed
