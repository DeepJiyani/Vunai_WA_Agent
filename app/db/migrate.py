"""Apply the SQL files in app/db/migrations in order, once each.

Usage:
    python -m app.db.migrate            # apply pending migrations to DATABASE_URL
    python -m app.db.migrate --status   # list applied and pending migrations
    python -m app.db.migrate --test     # use TEST_DATABASE_URL instead

Rules:
- Files are named NNN_name.sql (three digits, lowercase name) and run in number order.
- Each file runs in one transaction together with its schema_migrations row.
- An applied file must never change; add a new migration instead.
- The API and worker never migrate by themselves; they refuse to start while
  a migration is pending (see ``assert_schema_current``).
"""

import argparse
import asyncio
import hashlib
import re
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

import asyncpg

from app.db.pool import Connection

MIGRATIONS_DIR = Path(__file__).parent / "migrations"
_FILE_NAME = re.compile(r"^(\d{3})_([a-z0-9_]+)\.sql$")
# Any fixed number works; all migration runners on one database share it.
_LOCK_KEY = 7_202_612_070

_CREATE_TABLE = """
CREATE TABLE IF NOT EXISTS schema_migrations (
    version    integer     PRIMARY KEY,
    name       text        NOT NULL,
    checksum   text        NOT NULL,
    applied_at timestamptz NOT NULL DEFAULT now()
)
"""


class MigrationError(Exception):
    """The migration files or the database's migration history are not usable."""


@dataclass(frozen=True)
class Migration:
    version: int
    name: str
    sql: str
    checksum: str

    @property
    def label(self) -> str:
        return f"{self.version:03d}_{self.name}"


def checksum(sql: str) -> str:
    """SHA-256 of the file with line endings normalised, so CRLF and LF match."""
    normalised = sql.replace("\r\n", "\n").replace("\r", "\n")
    return hashlib.sha256(normalised.encode("utf-8")).hexdigest()


def load_migrations(directory: Path = MIGRATIONS_DIR) -> list[Migration]:
    """Read and check every migration file, sorted by number."""
    migrations: list[Migration] = []
    seen: dict[int, str] = {}
    for path in sorted(p for p in directory.iterdir() if p.is_file()):
        match = _FILE_NAME.match(path.name)
        if not match:
            raise MigrationError(f"{path.name}: migration files must be named NNN_name.sql")
        version = int(match.group(1))
        if version in seen:
            raise MigrationError(
                f"{path.name}: number {version:03d} is also used by {seen[version]}"
            )
        seen[version] = path.name
        sql = path.read_text(encoding="utf-8")
        migrations.append(Migration(version, match.group(2), sql, checksum(sql)))
    return sorted(migrations, key=lambda m: m.version)


async def _history(conn: Connection) -> dict[int, asyncpg.Record]:
    """Applied migrations by version; empty if the table does not exist yet.

    Only the schema that new tables go into counts (the first on the search path), so
    a history table in a later schema on the path is never taken for this one's.
    """
    exists = await conn.fetchval(
        "SELECT to_regclass(quote_ident(current_schema()) || '.schema_migrations') IS NOT NULL"
    )
    if not exists:
        return {}
    rows = await conn.fetch("SELECT version, name, checksum, applied_at FROM schema_migrations")
    return {row["version"]: row for row in rows}


def _pending(
    migrations: Sequence[Migration], history: dict[int, asyncpg.Record]
) -> list[Migration]:
    """Check the files against the history and return the ones still to apply."""
    by_version = {m.version: m for m in migrations}
    for version, row in history.items():
        migration = by_version.get(version)
        if migration is None:
            raise MigrationError(f"{version:03d}_{row['name']} was applied but its file is missing")
        if migration.checksum != row["checksum"]:
            raise MigrationError(
                f"{migration.label} changed after it was applied; "
                "never edit an applied migration, add a new one"
            )

    pending = [m for m in migrations if m.version not in history]
    latest = max(history, default=0)
    too_old = [m.label for m in pending if m.version < latest]
    if too_old:
        raise MigrationError(
            f"{', '.join(too_old)} would run after {latest:03d}, which is already applied; "
            "give it a higher number"
        )
    return pending


async def pending_migrations(
    conn: Connection, migrations: Sequence[Migration] | None = None
) -> list[Migration]:
    """Migrations not yet applied. Changes nothing in the database."""
    migrations = load_migrations() if migrations is None else migrations
    return _pending(migrations, await _history(conn))


async def assert_schema_current(
    conn: Connection, migrations: Sequence[Migration] | None = None
) -> None:
    """Raise if any migration is pending; processes call this at startup."""
    pending = await pending_migrations(conn, migrations)
    if pending:
        names = ", ".join(m.label for m in pending)
        raise MigrationError(f"Pending migrations: {names}. Run: python -m app.db.migrate")


async def run_migrations(
    conn: Connection, migrations: Sequence[Migration] | None = None
) -> list[Migration]:
    """Apply every pending migration in order and return the ones applied.

    A database-wide advisory lock makes concurrent runners take turns, so each
    migration runs exactly once.
    """
    migrations = load_migrations() if migrations is None else migrations
    await conn.execute("SELECT pg_advisory_lock($1)", _LOCK_KEY)
    try:
        await conn.execute(_CREATE_TABLE)
        pending = _pending(migrations, await _history(conn))
        for migration in pending:
            async with conn.transaction():
                await conn.execute(migration.sql)
                await conn.execute(
                    "INSERT INTO schema_migrations (version, name, checksum) VALUES ($1, $2, $3)",
                    migration.version,
                    migration.name,
                    migration.checksum,
                )
        return pending
    finally:
        await conn.execute("SELECT pg_advisory_unlock($1)", _LOCK_KEY)


async def _print_status(conn: Connection) -> None:
    migrations = load_migrations()
    history = await _history(conn)
    pending = {m.version for m in _pending(migrations, history)}
    for migration in migrations:
        if migration.version in pending:
            print(f"  pending  {migration.label}")
        else:
            applied_at = history[migration.version]["applied_at"]
            print(f"  applied  {migration.label}  ({applied_at:%Y-%m-%d %H:%M} UTC)")
    if not migrations:
        print("  no migration files")


async def _main(dsn: str, status_only: bool) -> None:
    conn = await asyncpg.connect(dsn)
    try:
        if status_only:
            await _print_status(conn)
            return
        applied = await run_migrations(conn)
        for migration in applied:
            print(f"  applied  {migration.label}")
        print(f"{len(applied)} migration(s) applied." if applied else "Database is up to date.")
    finally:
        await conn.close()


def main() -> None:
    from app.core.config import get_settings

    parser = argparse.ArgumentParser(description="Apply database migrations.")
    parser.add_argument("--status", action="store_true", help="list applied and pending")
    parser.add_argument("--test", action="store_true", help="use TEST_DATABASE_URL")
    args = parser.parse_args()

    settings = get_settings()
    dsn = settings.TEST_DATABASE_URL if args.test else settings.DATABASE_URL
    if not dsn:
        name = "TEST_DATABASE_URL" if args.test else "DATABASE_URL"
        sys.exit(f"{name} is not set. Run: python -m scripts.init_env")
    try:
        asyncio.run(_main(dsn, args.status))
    except MigrationError as exc:
        sys.exit(f"Migration error: {exc}")
    except (OSError, asyncpg.PostgresError) as exc:
        sys.exit(f"Cannot use the database: {exc}. Is it running? docker compose up -d --wait")


if __name__ == "__main__":
    main()
