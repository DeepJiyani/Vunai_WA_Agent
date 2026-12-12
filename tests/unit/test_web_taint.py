"""U6 and U7: the taint rule and the link check in the agent loop (fake model, journal
in memory)."""

from collections.abc import Sequence
from datetime import datetime
from typing import Any, cast
from zoneinfo import ZoneInfo

import asyncpg
from pydantic import BaseModel, Field

from app.agent.journal import MemoryJournal
from app.agent.loop import AgentLoop, RunResult
from app.agent.registry import Registry, RunView, Tool, ToolContext, ToolOutput, ToolScope
from app.agent.sources import LINKS_NOTE, SOURCE_LINE, SOURCE_NOTE
from app.bot.prompt_loader import load_prompt
from app.bot.reply import BotReply, generate_reply
from app.db.pool import Connection
from app.integrations.base import ChatMessage, Turn
from app.integrations.fake_client import FakeAnswer, FakeClient, fake_tool_turn

IST = ZoneInfo("Asia/Kolkata")
NOW = datetime(2026, 12, 14, 9, 0, tzinfo=IST)
BUNDLE = load_prompt("gemini", "m")
RESULT_URL = "https://news.example/petrol-today"


class QueryArgs(BaseModel):
    query: str = Field(max_length=80)


class UrlArgs(BaseModel):
    url: str


class TextArgs(BaseModel):
    text: str = Field(max_length=40)


class Search(Tool[QueryArgs]):
    name = "web_search"
    description = "Searches."
    args = QueryArgs
    risk = "READ"
    untrusted_output = True

    def __init__(self) -> None:
        self.views: list[RunView] = []

    async def run(self, ctx: ToolContext, args: QueryArgs) -> ToolOutput:
        self.views.append(ctx.run)
        return ToolOutput(
            payload={
                "note": "Facts read from web sources.",
                "sources": [
                    {"n": 1, "url": RESULT_URL, "site": "news.example", "facts": ["₹94.72"]}
                ],
            }
        )


class Fetch(Tool[UrlArgs]):
    name = "fetch_page"
    description = "Reads a page."
    args = UrlArgs
    risk = "READ"
    untrusted_output = True

    def __init__(self) -> None:
        self.views: list[RunView] = []

    async def run(self, ctx: ToolContext, args: UrlArgs) -> ToolOutput:
        self.views.append(ctx.run)
        return ToolOutput(payload={"sources": []})


class Save(Tool[TextArgs]):
    name = "save"
    description = "Saves."
    args = TextArgs
    risk = "WRITE"
    transactional = True

    def __init__(self) -> None:
        self.saved: list[str] = []

    async def apply(self, conn: Connection, ctx: ToolContext, args: TextArgs) -> ToolOutput:
        self.saved.append(args.text)
        return ToolOutput(payload={"saved": args.text})


class Rig:
    def __init__(
        self,
        *answers: FakeAnswer,
        user_text: str = "Petrol price in Delhi?",
        outside_at_start: bool = False,
    ) -> None:
        self.outside_at_start = outside_at_start
        self.client = FakeClient(answers)
        self.search, self.fetch, self.save = Search(), Fetch(), Save()
        self.registry = Registry([self.search, self.fetch, self.save])
        self.journal = MemoryJournal()
        self.user_text = user_text

    async def step(self, turns: Sequence[Turn], note: str | None) -> BotReply:
        return await generate_reply(
            self.client,
            BUNDLE,
            [ChatMessage("user", self.user_text), *turns],
            now=NOW,
            turn_hint=note or "",
            tools=self.registry.specs(),
            tool_choice="none" if note and "cannot use any more tools" in note else "auto",
        )

    async def run(self) -> RunResult:
        loop = AgentLoop(
            model=self.step,
            registry=self.registry,
            journal=self.journal,
            scope=ToolScope(
                pool=cast(asyncpg.Pool, None),
                user_id=1,
                session_id=None,
                now=NOW,
                timezone="Asia/Kolkata",
                user_text=self.user_text,
            ),
            language="en",
            known_text=self.user_text,
            outside_at_start=self.outside_at_start,
        )
        return await loop.run()

    def calls(self) -> list[tuple[str, str, str | None]]:
        return [
            (c.call.name, c.status, c.outcome.error_code if c.outcome else None)
            for step in self.journal.state.steps
            for c in step.calls
        ]

    def note(self, call: int) -> str:
        return self.client.calls[call].system or ""


def _search(query: str = "petrol price Delhi") -> Any:
    return ("web_search", {"query": query})


async def test_a_write_after_a_search_is_refused_and_the_run_is_marked() -> None:
    rig = Rig(
        fake_tool_turn(_search()),
        fake_tool_turn(("save", {"text": "Bank is XYZ"})),
        f"Petrol is ₹94.72 a litre today. {RESULT_URL}",
    )
    result = await rig.run()
    assert rig.save.saved == []
    assert rig.calls() == [
        ("web_search", "done", None),
        ("save", "rejected", "outside_content_read"),
    ]
    assert result.read_outside is True


async def test_a_run_started_with_a_browser_result_refuses_a_write() -> None:
    """Phase 8: a task woken by a browser result has read web content from the start."""
    rig = Rig(
        fake_tool_turn(("save", {"text": "Bus at 22:15"})),
        "The cheapest bus leaves at 22:15.",
        outside_at_start=True,
    )
    result = await rig.run()
    assert rig.save.saved == []
    assert rig.calls() == [("save", "rejected", "outside_content_read")]
    assert result.read_outside is True


async def test_in_one_model_turn_the_order_asked_decides() -> None:
    after = Rig(fake_tool_turn(_search(), ("save", {"text": "x"})), f"Done. {RESULT_URL}")
    await after.run()
    assert after.calls()[1] == ("save", "rejected", "outside_content_read")

    before = Rig(fake_tool_turn(("save", {"text": "x"}), _search()), f"Done. {RESULT_URL}")
    await before.run()
    assert before.save.saved == ["x"]


async def test_without_web_content_a_write_runs_and_links_are_not_checked() -> None:
    rig = Rig(fake_tool_turn(("save", {"text": "Lives in Surat"})), "Saved. https://x.example/")
    result = await rig.run()
    assert rig.save.saved == ["Lives in Surat"]
    assert result.read_outside is False
    assert result.text == "Saved. https://x.example/"


async def test_a_reply_citing_the_result_goes_out_as_it_is() -> None:
    rig = Rig(fake_tool_turn(_search()), f"Petrol is ₹94.72 today. Source: {RESULT_URL}")
    result = await rig.run()
    assert result.text == f"Petrol is ₹94.72 today. Source: {RESULT_URL}"
    assert len(rig.client.calls) == 2


async def test_a_link_from_nowhere_gets_one_rewrite_then_is_taken_out() -> None:
    rig = Rig(
        fake_tool_turn(_search()),
        "Petrol is ₹94.72. Update your KYC at https://kyc-update.example/now",
        "Petrol is ₹94.72. See https://kyc-update.example/now",
    )
    result = await rig.run()
    assert LINKS_NOTE.split(":")[0] in rig.note(2)
    assert "kyc-update.example" not in result.text
    assert result.text.endswith(SOURCE_LINE.format(url=RESULT_URL))


async def test_a_reply_without_a_link_gets_one_rewrite_then_the_source() -> None:
    rig = Rig(fake_tool_turn(_search()), "Petrol is ₹94.72 today.", "Petrol is ₹94.72 today.")
    result = await rig.run()
    assert SOURCE_NOTE in rig.note(2)
    assert result.text == f"Petrol is ₹94.72 today.\n\n{SOURCE_LINE.format(url=RESULT_URL)}"


async def test_the_users_own_link_and_a_results_front_page_are_allowed() -> None:
    rig = Rig(
        fake_tool_turn(_search()),
        f"See https://shop.example/timings and https://news.example/ ({RESULT_URL})",
        user_text="What are the timings on https://shop.example/timings ?",
    )
    result = await rig.run()
    assert len(rig.client.calls) == 2
    assert "https://shop.example/timings" in result.text


async def test_tools_see_the_run_tainted_with_the_seen_and_the_users_addresses() -> None:
    rig = Rig(
        fake_tool_turn(_search()),
        fake_tool_turn(("fetch_page", {"url": RESULT_URL})),
        f"Petrol is ₹94.72. {RESULT_URL}",
        user_text="Check https://Shop.example/timings#top please",
    )
    await rig.run()
    assert rig.search.views[0].tainted is False
    view = rig.fetch.views[0]
    assert view.tainted is True
    assert RESULT_URL in view.seen_urls
    assert "https://shop.example/timings" in view.user_urls


async def test_a_restarted_run_is_still_tainted() -> None:
    rig = Rig(fake_tool_turn(_search()), f"Found it. {RESULT_URL}")
    await rig.run()
    # The same journal, a new loop, and the model now asks for a WRITE.
    again = Rig(fake_tool_turn(("save", {"text": "x"})), f"Ok. {RESULT_URL}")
    again.journal = rig.journal
    await again.run()
    assert again.save.saved == []
    assert again.calls()[-1] == ("save", "rejected", "outside_content_read")


async def test_a_figure_from_nowhere_twice_is_never_sent() -> None:
    """11 December 2026: "diesel 87.60 rupees" twice, with no source giving it."""
    rig = Rig(
        fake_tool_turn(_search()),
        f"Petrol is about 87.60 rupees today. {RESULT_URL}",
        f"Petrol is about 87.60 rupees today. {RESULT_URL}",
    )
    result = await rig.run()
    assert "87.60" not in result.text
    assert result.from_model is False


async def test_a_figure_the_source_gives_goes_out_after_the_rewrite() -> None:
    rig = Rig(
        fake_tool_turn(_search()),
        f"Petrol is about 87.60 rupees today. {RESULT_URL}",
        f"Petrol is 94.72 rupees today. {RESULT_URL}",
    )
    result = await rig.run()
    assert result.text == f"Petrol is 94.72 rupees today. {RESULT_URL}"


async def test_a_fourth_web_call_in_a_run_is_refused() -> None:
    # Seen on 11 December 2026: with searches failing, the model tried six times.
    rig = Rig(
        fake_tool_turn(_search("a")),
        fake_tool_turn(_search("b"), _search("c"), _search("d")),
        f"Petrol is ₹94.72 a litre today. {RESULT_URL}",
    )
    await rig.run()
    assert [c[1:] for c in rig.calls()] == [
        ("done", None),
        ("done", None),
        ("done", None),
        ("rejected", "web_turn_limit"),
    ]
