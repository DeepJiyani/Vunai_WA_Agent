"""The ``memories`` table: lasting facts about a user.

Facts are in plain English with names in their original script. A fact is added or
replaced in place; it is deleted only when the user asks (the ``forget`` tool), and
all of a user's facts go with the user.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Literal, cast
from uuid import UUID

import asyncpg

from app.db.pool import Connection

MemoryKind = Literal["profile", "preference", "fact"]
KINDS: tuple[MemoryKind, ...] = ("profile", "preference", "fact")
MAX_TEXT_CHARS = 300  # the table's own limit; the extractor keeps facts shorter

COLUMNS = "id, user_id, kind, text, importance, source_session_id, updated_at"


@dataclass(frozen=True)
class Memory:
    id: int
    user_id: int
    kind: MemoryKind
    text: str
    importance: int  # 1 to 5
    source_session_id: int | None
    updated_at: datetime


def from_row(row: asyncpg.Record) -> Memory:
    return Memory(
        id=row["id"],
        user_id=row["user_id"],
        kind=cast(MemoryKind, row["kind"]),
        text=row["text"],
        importance=row["importance"],
        source_session_id=row["source_session_id"],
        updated_at=row["updated_at"],
    )


async def add(
    conn: Connection,
    *,
    user_id: int,
    kind: MemoryKind,
    text: str,
    importance: int,
    source_session_id: int | None = None,
    tool_key: UUID | None = None,
) -> Memory:
    """``tool_key`` is the key of the tool call that saved the fact, if one did."""
    row = await conn.fetchrow(
        f"""
        INSERT INTO memories (user_id, kind, text, importance, source_session_id, tool_key)
        VALUES ($1, $2, $3, $4, $5, $6)
        RETURNING {COLUMNS}
        """,
        user_id,
        kind,
        text,
        importance,
        source_session_id,
        tool_key,
    )
    assert row is not None  # an insert always returns its row
    return from_row(row)


async def replace(
    conn: Connection,
    memory_id: int,
    *,
    user_id: int,
    kind: MemoryKind,
    text: str,
    importance: int,
    source_session_id: int | None = None,
) -> bool:
    """Change one of the user's facts in place; False if the user has no such fact.

    Its embeddings describe the old text, so they are deleted; they are made again
    for the new text.
    """
    changed = await conn.fetchval(
        """
        UPDATE memories
        SET kind = $3, text = $4, importance = $5, source_session_id = $6, updated_at = now()
        WHERE id = $1 AND user_id = $2
        RETURNING id
        """,
        memory_id,
        user_id,
        kind,
        text,
        importance,
        source_session_id,
    )
    if changed is None:
        return False
    await conn.execute("DELETE FROM memory_embeddings WHERE memory_id = $1", memory_id)
    return True


async def delete(conn: Connection, user_id: int, memory_ids: Sequence[int]) -> list[Memory]:
    """Delete those of the user's facts that have these IDs (their embeddings go with
    them); returns the facts deleted. Another user's IDs delete nothing."""
    rows = await conn.fetch(
        f"""
        DELETE FROM memories WHERE user_id = $1 AND id = ANY($2::bigint[])
        RETURNING {COLUMNS}
        """,
        user_id,
        list(memory_ids),
    )
    order = {memory_id: n for n, memory_id in enumerate(memory_ids)}
    return sorted((from_row(row) for row in rows), key=lambda m: order[m.id])


async def list_for_user(
    conn: Connection, user_id: int, kinds: Sequence[MemoryKind] = KINDS
) -> list[Memory]:
    """The user's facts of these kinds: most important first, then the latest."""
    rows = await conn.fetch(
        f"""
        SELECT {COLUMNS} FROM memories
        WHERE user_id = $1 AND kind = ANY($2::text[])
        ORDER BY importance DESC, updated_at DESC, id DESC
        """,
        user_id,
        list(kinds),
    )
    return [from_row(row) for row in rows]


async def with_words(
    conn: Connection, user_id: int, words: Sequence[str], *, limit: int
) -> list[Memory]:
    """The user's facts of kind ``fact`` that contain any of ``words``: those with
    the most of them first, then the most important."""
    if not words:
        return []
    rows = await conn.fetch(
        f"""
        SELECT {", ".join("m." + column for column in COLUMNS.split(", "))}
        FROM memories m
        CROSS JOIN LATERAL (
            SELECT count(*) AS found
            FROM unnest($2::text[]) AS word
            WHERE to_tsvector('simple', m.text) @@ plainto_tsquery('simple', word)
        ) hits
        WHERE m.user_id = $1 AND m.kind = 'fact' AND hits.found > 0
        ORDER BY hits.found DESC, m.importance DESC, m.updated_at DESC, m.id DESC
        LIMIT $3
        """,
        user_id,
        list(words),
        limit,
    )
    return [from_row(row) for row in rows]


async def count(conn: Connection, user_id: int) -> int:
    found = await conn.fetchval("SELECT count(*) FROM memories WHERE user_id = $1", user_id)
    return found or 0
