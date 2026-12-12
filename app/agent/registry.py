"""Tools and the registry that holds them.

A tool declares what the model may know of it (name, description, the schema of its
arguments) and what code needs (risk level, timeout, whether its output comes from
outside, how its arguments are redacted for the journal). How it runs depends on
where its effect lands:

- a READ, or a tool with an effect outside our database, implements ``run``;
- a WRITE inside our database implements ``apply``, which runs in the same fenced
  transaction that marks its journal row done, so the effect happens exactly once;
- an outside WRITE (from Phase 4) also implements ``find_by_key``: after a crash it
  looks for what the call created, by the key the call stored on it.
"""

import re
from abc import ABC
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime
from typing import Any, ClassVar, Generic, Literal, TypeVar
from uuid import UUID

import asyncpg
from pydantic import BaseModel, ValidationError

from app.db.pool import Connection
from app.integrations.base import ToolSpec

Risk = Literal["READ", "NOTE", "WRITE", "IRREVERSIBLE"]
# NOTE (Phase 6): changes only the agent's own notes about a task; allowed after web content.
MAX_TOOL_TIMEOUT_S = 30.0  # a single tool must stay well inside the 60-second lock lease
_NAME = re.compile(r"^[a-z][a-z_]{0,39}$")

Args = TypeVar("Args", bound=BaseModel)


class NoArgs(BaseModel):
    """For a tool that takes no arguments."""


@dataclass(frozen=True)
class RunView:
    """What a tool may know of the run it is called in (Phase 5).

    ``tainted``: the run has read outside content before this call. ``seen_urls``: the
    addresses its web results gave; ``user_urls``: those in the user's own messages.
    Both are normalised (``app/web/addresses.normalize_url``).
    """

    tainted: bool = False
    seen_urls: frozenset[str] = frozenset()
    user_urls: frozenset[str] = frozenset()


@dataclass(frozen=True)
class ToolContext:
    """What a tool may use. ``key`` is unique to the call and the same after a restart."""

    pool: asyncpg.Pool
    user_id: int
    session_id: int | None
    key: UUID
    now: datetime  # in the user's time zone
    timezone: str
    run: RunView = RunView()
    user_text: str = ""  # the user's messages of this turn
    private_text: str = ""  # what the bot knows of the user: must not leave in a query
    earlier_text: str = ""  # the user's own messages just before this turn
    approved: bool = False  # the user approved exactly this call (Phase 6)
    task_id: int | None = None  # the task this run works on, if it woke for one


@dataclass(frozen=True)
class ToolScope:
    """What every call of one run shares; ``for_call`` adds the call's own key."""

    pool: asyncpg.Pool
    user_id: int
    session_id: int | None
    now: datetime  # in the user's time zone
    timezone: str
    user_text: str = ""  # the user's messages of this turn
    private_text: str = ""  # what the bot knows of the user (facts, phone)
    earlier_text: str = ""  # the user's own messages just before this turn
    task_id: int | None = None  # the task this run woke for

    def for_call(self, key: UUID, run: RunView | None = None) -> "ToolContext":
        return ToolContext(
            pool=self.pool,
            user_id=self.user_id,
            session_id=self.session_id,
            key=key,
            now=self.now,
            timezone=self.timezone,
            run=run or RunView(),
            user_text=self.user_text,
            private_text=self.private_text,
            earlier_text=self.earlier_text,
            task_id=self.task_id,
        )


ReportAction = Literal["saved", "forgot", "language", "reminder_set", "reminder_cancelled"]


@dataclass(frozen=True)
class Report:
    """A change the user must hear about even when the model gives no reply, such as
    "Saved: Lives in Surat". Code writes the line in the user's language."""

    action: ReportAction
    detail: str


@dataclass(frozen=True)
class ToolOutput:
    """What a tool returned.

    ``payload`` goes to the model. ``digest_line`` goes to the run's digest for the
    next turns, and ``report`` to a message written by code when the run cannot end
    with the model's own reply. ``checkable`` are the values (times, amounts, IDs) the
    reply may quote: the number check compares the reply against them.
    """

    payload: dict[str, Any]
    digest_line: str | None = None
    report: Report | None = None
    checkable: tuple[str, ...] = ()


class ToolRefused(Exception):
    """The tool would not act on these arguments (for example, a fact with a card
    number). Nothing happened; the reason goes back to the model."""

    def __init__(self, code: str, detail: str) -> None:
        super().__init__(detail)
        self.code = code
        self.detail = detail


class Tool(ABC, Generic[Args]):
    """One tool. Subclasses set the class attributes and implement ``run`` or ``apply``."""

    name: ClassVar[str]
    description: ClassVar[str]
    args: ClassVar[type[BaseModel]]
    risk: ClassVar[Risk]
    timeout_s: ClassVar[float] = 10.0
    untrusted_output: ClassVar[bool] = False  # its output comes from outside (Phase 5)
    transactional: ClassVar[bool] = False  # a WRITE that lands in our database
    never_after_outside: ClassVar[bool] = False  # refused, not approved, after outside content

    def redact(self, args: Args) -> dict[str, Any]:
        """What the journal may keep of the arguments. By default nothing."""
        return {}

    async def recheck(self, ctx: ToolContext, args: Args) -> str | None:
        """Just before an approved call runs (Phase 6): why it may no longer run, or None.
        By default nothing; ``apply`` still checks what it always checks."""
        return None

    def summary(self, args: Args, timezone: str) -> str:
        """What the user approves, written by code from the exact arguments (Phase 6).
        A tool that can need approval says it in its own words."""
        shown = ", ".join(f"{k}: {v}" for k, v in args.model_dump(exclude_none=True).items())
        return f"{self.name} ({shown})"[:600]

    def approval_note(self, args: Args, known: str) -> str | None:
        """A line code adds under the summary of an approval (Phase 7: a recipient the
        user never gave). ``known`` is what the user wrote, their facts and the senders
        of emails read in the run. By default none."""
        return None

    async def run(self, ctx: ToolContext, args: Args) -> ToolOutput:
        raise NotImplementedError(f"{self.name} has no run")

    async def apply(self, conn: Connection, ctx: ToolContext, args: Args) -> ToolOutput:
        raise NotImplementedError(f"{self.name} has no apply")

    async def find_by_key(self, ctx: ToolContext, key: UUID) -> ToolOutput | None:
        raise NotImplementedError(f"{self.name} has no find_by_key")


class Registry:
    """The tools the model may use, checked once when the registry is built."""

    def __init__(self, tools: Iterable[Tool[Any]]) -> None:
        self._tools: dict[str, Tool[Any]] = {}
        for tool in tools:
            _check(tool)
            if tool.name in self._tools:
                raise ValueError(f"two tools are called {tool.name}")
            self._tools[tool.name] = tool

    def get(self, name: str) -> Tool[Any] | None:
        return self._tools.get(name)

    @property
    def names(self) -> list[str]:
        return list(self._tools)

    @property
    def tools(self) -> list[Tool[Any]]:
        return list(self._tools.values())

    def specs(self) -> tuple[ToolSpec, ...]:
        """The declarations sent to the model, in registration order."""
        return tuple(
            ToolSpec(name=t.name, description=t.description, parameters=_schema(t.args))
            for t in self._tools.values()
        )

    @staticmethod
    def parse(tool: Tool[Any], raw: dict[str, Any]) -> BaseModel:
        """The model's arguments, checked against the tool's model.

        Raises:
            ValidationError: they do not fit.
        """
        return tool.args.model_validate(raw)


def parameters_schema(args: type[BaseModel]) -> dict[str, Any]:
    """The JSON schema of a set of arguments as a tool declaration needs it; also used
    by the browser sub-agent (Phase 8) for its actions."""
    return _schema(args)


def _schema(args: type[BaseModel]) -> dict[str, Any]:
    """The JSON schema of a tool's arguments, without pydantic's titles and without the
    model's docstring (the tool's own description says what it does)."""

    def strip(node: Any) -> Any:
        if isinstance(node, dict):
            return {
                # "properties" maps argument names, which may well be "title" themselves
                k: {name: strip(s) for name, s in v.items()} if k == "properties" else strip(v)
                for k, v in node.items()
                if k != "title"
            }
        if isinstance(node, list):
            return [strip(v) for v in node]
        return node

    schema = strip(args.model_json_schema())
    schema.pop("description", None)
    schema.setdefault("properties", {})
    return schema


def _overrides(tool: Tool[Any], method: str) -> bool:
    return getattr(type(tool), method) is not getattr(Tool, method)


def _check(tool: Tool[Any]) -> None:
    """Refuse a tool that would break the rules of the loop."""
    if not _NAME.match(tool.name):
        raise ValueError(f"tool name {tool.name!r}: lower case letters and _ only")
    if not tool.description.strip():
        raise ValueError(f"{tool.name} needs a description")
    if not 0 < tool.timeout_s <= MAX_TOOL_TIMEOUT_S:
        raise ValueError(f"{tool.name}: the timeout must be between 0 and {MAX_TOOL_TIMEOUT_S} s")
    if tool.transactional:
        if tool.risk not in ("WRITE", "NOTE") or not _overrides(tool, "apply"):
            raise ValueError(f"{tool.name}: a transactional tool is a WRITE or NOTE with apply")
    elif tool.risk == "NOTE":
        raise ValueError(f"{tool.name}: a NOTE changes only our database, so it is transactional")
    elif not _overrides(tool, "run"):
        raise ValueError(f"{tool.name} needs run")
    if tool.risk == "WRITE" and not tool.transactional and not _overrides(tool, "find_by_key"):
        raise ValueError(f"{tool.name}: an outside WRITE needs find_by_key")


def invalid_arguments(error: ValidationError) -> str:
    """A short description of what was wrong, for the model."""
    problems = [
        f"{'.'.join(str(p) for p in item['loc']) or 'arguments'}: {item['msg']}"
        for item in error.errors()
    ]
    return "; ".join(problems[:5])
