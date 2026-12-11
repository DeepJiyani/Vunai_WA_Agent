"""The memory tools: ``remember``, ``forget``, ``recall_memory`` and ``list_known``.

A fact saved here passes the same checks as one the session-close extractor picks:
a short note in English about the user, no long number, room left. The two WRITEs
land in our database, so each commits with its journal row (``apply``).
"""

from typing import Any, Literal

from pydantic import BaseModel, Field

from app.agent.registry import NoArgs, Report, Tool, ToolContext, ToolOutput, ToolRefused
from app.db.pool import Connection
from app.db.repos import memories
from app.db.repos.memories import Memory
from app.memory import retrieval
from app.memory.embedder import Embedder
from app.memory.extractor import (
    FORGOT_PREFIX,
    MAX_FACT_CHARS,
    MAX_FACTS_PER_USER,
    fact_key,
    is_english_note,
)
from app.memory.numbers import has_long_number, names_a_secret

MAX_LISTED = 30  # facts list_known shows, the most important first: one result's size cap
MAX_FOUND = 8  # facts one search returns
MAX_FORGET = 10  # facts one call may delete


def _shown(fact: Memory) -> dict[str, Any]:
    return {"id": fact.id, "kind": fact.kind, "importance": fact.importance, "text": fact.text}


class RememberArgs(BaseModel):
    text: str = Field(
        description="The fact as a short note in English about the user, in the third "
        "person, e.g. 'Lives in Surat' or 'Daughter Riya studies in Pune'. Names may stay "
        "in their own script.",
        min_length=1,
        max_length=MAX_FACT_CHARS,
    )
    kind: Literal["profile", "preference", "fact"] = Field(
        default="fact",
        description="profile: who the user is (name, city, family, work). preference: how "
        "they want to be answered. fact: anything else worth keeping.",
    )
    importance: int = Field(
        default=3, ge=1, le=5, description="5: always needed, 1: a passing detail."
    )


class Remember(Tool[RememberArgs]):
    name = "remember"
    description = (
        "Save a fact about the user for later conversations. Use it when the user asks "
        "you to remember something, or tells you something about themselves that will "
        "matter later. Never save a phone, card, bank or ID number, or a password."
    )
    args = RememberArgs
    risk = "WRITE"
    transactional = True
    timeout_s = 5.0

    def redact(self, args: RememberArgs) -> dict[str, Any]:
        return {"kind": args.kind, "importance": args.importance, "chars": len(args.text)}

    def summary(self, args: RememberArgs, timezone: str) -> str:
        return f"Remember: {' '.join(args.text.split())}"

    async def apply(self, conn: Connection, ctx: ToolContext, args: RememberArgs) -> ToolOutput:
        text = " ".join(args.text.split())
        if has_long_number(text):
            raise ToolRefused(
                "long_number", "Not saved: notes may not hold long numbers. Nothing was saved."
            )
        if names_a_secret(text):
            raise ToolRefused(
                "secret",
                "Not saved: passwords, PINs, OTPs and CVVs are never saved. Tell the user so.",
            )
        if not is_english_note(text):
            raise ToolRefused(
                "not_an_english_note",
                "Not saved: write the note in English about the user, in the third person "
                "(e.g. 'Lives in Surat'); names may stay in their own script.",
            )
        stored = await memories.list_for_user(conn, ctx.user_id)
        same = next((fact for fact in stored if fact_key(fact.text) == fact_key(text)), None)
        if same is not None:
            return ToolOutput(payload={"already_known": True, "id": same.id, "text": same.text})
        if len(stored) >= MAX_FACTS_PER_USER:
            raise ToolRefused(
                "memory_full",
                "Not saved: the memory is full. The user can ask to forget older facts.",
            )
        fact = await memories.add(
            conn,
            user_id=ctx.user_id,
            kind=args.kind,
            text=text,
            importance=args.importance,
            source_session_id=ctx.session_id,
            tool_key=ctx.key,
        )
        return ToolOutput(
            payload={"saved": True, "id": fact.id, "text": fact.text},
            digest_line=f"Saved fact {fact.id}: {fact.text}",
            report=Report("saved", fact.text),
        )


class ForgetArgs(BaseModel):
    ids: list[int] = Field(
        description="The IDs of the facts to delete, as recall_memory or list_known show them.",
        min_length=1,
        max_length=MAX_FORGET,
    )


class Forget(Tool[ForgetArgs]):
    name = "forget"
    description = (
        "Delete facts about the user, at once and for good. Use it only when the user asks "
        "you to forget or remove something. Find the IDs first with recall_memory or "
        "list_known, and delete only the facts the user meant."
    )
    args = ForgetArgs
    risk = "WRITE"
    transactional = True
    timeout_s = 5.0

    def redact(self, args: ForgetArgs) -> dict[str, Any]:
        return {"ids": args.ids}

    def summary(self, args: ForgetArgs, timezone: str) -> str:
        return f"Forget fact(s) {', '.join(str(i) for i in args.ids)}"

    async def apply(self, conn: Connection, ctx: ToolContext, args: ForgetArgs) -> ToolOutput:
        ids = list(dict.fromkeys(args.ids))
        removed = await memories.delete(conn, ctx.user_id, ids)
        if not removed:
            raise ToolRefused(
                "not_found",
                "No fact has these IDs, so nothing was deleted. Look them up with "
                "recall_memory or list_known.",
            )
        gone = {fact.id for fact in removed}
        texts = "; ".join(fact.text for fact in removed)
        return ToolOutput(
            payload={
                "deleted": [{"id": fact.id, "text": fact.text} for fact in removed],
                "not_found": [memory_id for memory_id in ids if memory_id not in gone],
            },
            digest_line=f"{FORGOT_PREFIX}{texts}",
            report=Report("forgot", texts),
        )


class RecallArgs(BaseModel):
    query: str = Field(
        description="What to look for, in English, e.g. 'daughter school' or 'favourite food'.",
        min_length=1,
        max_length=200,
    )


class RecallMemory(Tool[RecallArgs]):
    name = "recall_memory"
    description = (
        "Search the saved facts about the user, with their IDs. Use it when the facts in "
        "your instructions do not answer the question, or to find the ID of a fact to "
        "forget."
    )
    args = RecallArgs
    risk = "READ"
    timeout_s = 8.0

    def __init__(self, embedder: Embedder) -> None:
        self._embedder = embedder

    def redact(self, args: RecallArgs) -> dict[str, Any]:
        return {"chars": len(args.query)}

    async def run(self, ctx: ToolContext, args: RecallArgs) -> ToolOutput:
        found = await retrieval.search(
            ctx.pool, self._embedder, ctx.user_id, args.query, limit=MAX_FOUND
        )
        payload: dict[str, Any] = {"facts": [_shown(fact) for fact in found]}
        if not found:
            payload["note"] = "No saved fact matches."
        return ToolOutput(payload=payload)


class ListKnown(Tool[NoArgs]):
    name = "list_known"
    description = (
        "List every saved fact about the user, with their IDs, the most important first. "
        "Use it when the user asks what you know or remember about them."
    )
    args = NoArgs
    risk = "READ"
    timeout_s = 5.0

    async def run(self, ctx: ToolContext, args: NoArgs) -> ToolOutput:
        async with ctx.pool.acquire() as conn:
            facts = await memories.list_for_user(conn, ctx.user_id)
        payload: dict[str, Any] = {
            "facts": [_shown(fact) for fact in facts[:MAX_LISTED]],
            "total": len(facts),
        }
        if len(facts) > MAX_LISTED:
            payload["note"] = f"Only the {MAX_LISTED} most important are listed."
        return ToolOutput(payload=payload)
