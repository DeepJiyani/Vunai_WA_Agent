"""The ``service_heartbeats`` table: when each service process started and was last seen."""

from dataclasses import dataclass
from datetime import datetime

from app.db.pool import Connection


@dataclass(frozen=True)
class Heartbeat:
    started_at: datetime
    seen_at: datetime


async def beat(conn: Connection, name: str, started_at: datetime) -> None:
    await conn.execute(
        """
        INSERT INTO service_heartbeats (name, started_at, seen_at) VALUES ($1, $2, now())
        ON CONFLICT (name) DO UPDATE SET started_at = EXCLUDED.started_at, seen_at = now()
        """,
        name,
        started_at,
    )


async def get(conn: Connection, name: str) -> Heartbeat | None:
    row = await conn.fetchrow(
        "SELECT started_at, seen_at FROM service_heartbeats WHERE name = $1", name
    )
    return Heartbeat(row["started_at"], row["seen_at"]) if row else None
