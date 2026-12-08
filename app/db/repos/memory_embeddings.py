"""The ``memory_embeddings`` table: one vector per fact and embedding model.

A change of model needs no migration: facts without a row for the new model are
embedded again. Searches compare only rows of one model and one size, and only the
rows of one user.
"""

from collections.abc import Sequence
from dataclasses import dataclass

from app.db.pool import Connection
from app.db.repos import memories
from app.db.repos.memories import Memory


@dataclass(frozen=True)
class Scored:
    memory: Memory
    similarity: float  # cosine similarity: 1 means the same direction


def vector_text(values: Sequence[float]) -> str:
    """pgvector's text form, e.g. ``[0.1,0.25]``; the query casts it to ``vector``."""
    return "[" + ",".join(repr(float(value)) for value in values) + "]"


async def save(
    conn: Connection,
    *,
    memory_id: int,
    model: str,
    embedding: Sequence[float],
    text: str | None = None,
) -> bool:
    """Store the fact's vector for this model, replacing an earlier one.

    With ``text``, the text that was embedded, the vector is only stored if the fact
    still says exactly that: False if it changed or is gone meanwhile.
    """
    saved = await conn.fetchval(
        """
        INSERT INTO memory_embeddings (memory_id, model, dimensions, embedding)
        SELECT m.id, $2, $3, $4::vector
        FROM memories m
        WHERE m.id = $1 AND ($5::text IS NULL OR m.text = $5)
        ON CONFLICT (memory_id, model) DO UPDATE
        SET dimensions = EXCLUDED.dimensions, embedding = EXCLUDED.embedding, created_at = now()
        RETURNING memory_id
        """,
        memory_id,
        model,
        len(embedding),
        vector_text(embedding),
        text,
    )
    return saved is not None


async def missing(
    conn: Connection, *, model: str, dimensions: int, limit: int, user_id: int | None = None
) -> list[Memory]:
    """Facts with no vector of this model and size, oldest first; of one user if given."""
    rows = await conn.fetch(
        f"""
        SELECT {", ".join("m." + column for column in memories.COLUMNS.split(", "))}
        FROM memories m
        WHERE ($4::bigint IS NULL OR m.user_id = $4)
          AND NOT EXISTS (
              SELECT 1 FROM memory_embeddings e
              WHERE e.memory_id = m.id AND e.model = $1 AND e.dimensions = $2
          )
        ORDER BY m.id
        LIMIT $3
        """,
        model,
        dimensions,
        limit,
        user_id,
    )
    return [memories.from_row(row) for row in rows]


async def closest(
    conn: Connection, *, user_id: int, model: str, embedding: Sequence[float], limit: int
) -> list[Scored]:
    """The user's facts of kind ``fact`` closest to ``embedding``, closest first."""
    rows = await conn.fetch(
        f"""
        SELECT {", ".join("m." + column for column in memories.COLUMNS.split(", "))},
               1 - (e.embedding <=> $2::vector) AS similarity
        FROM memories m
        JOIN memory_embeddings e
          ON e.memory_id = m.id AND e.model = $3 AND e.dimensions = $4
        WHERE m.user_id = $1 AND m.kind = 'fact'
        ORDER BY e.embedding <=> $2::vector
        LIMIT $5
        """,
        user_id,
        vector_text(embedding),
        model,
        len(embedding),
        limit,
    )
    return [Scored(memories.from_row(row), row["similarity"]) for row in rows]
