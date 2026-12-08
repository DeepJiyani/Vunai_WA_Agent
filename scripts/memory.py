"""See what the bot remembers about a user, or close their open session now.

Usage:
    python -m scripts.memory --phone 919800000000 --show
    python -m scripts.memory --phone 919800000000 --close-now

--show lists the user's latest sessions (times, open or closed, summary) and every
stored fact. --close-now makes the open session due at once, so a test of the memory
does not wait 45 minutes: the worker closes it as soon as the user has been quiet for
two minutes.

It prints stored text in the terminal, by design: it is for local use. Uses
DATABASE_URL from .env.
"""

import argparse
import asyncio
import sys
from datetime import datetime
from zoneinfo import ZoneInfo

import asyncpg

from app.core.config import get_settings
from app.db.repos import memories, sessions, users
from app.db.repos.sessions import Session
from scripts._console import use_utf8_console
from scripts.add_user import masked, phone_number


def _state(session: Session, zone: ZoneInfo) -> str:
    if session.closed_at is None:
        tries = f", {session.close_attempts} failed attempt(s)" if session.close_attempts else ""
        return f"open, close due {_local(session.close_after, zone)}{tries}"
    if session.summary is None:
        return f"closed {_local(session.closed_at, zone)} without a summary ({session.close_error})"
    return f"closed {_local(session.closed_at, zone)}"


def _local(moment: datetime, zone: ZoneInfo) -> str:
    return f"{moment.astimezone(zone):%d %b %H:%M}"


async def show(conn: asyncpg.Connection, user: users.User) -> None:
    zone = ZoneInfo(user.timezone)
    print(f"User {user.id} ({masked(user.phone)}), {user.status}, times in {user.timezone}")
    listed = await sessions.list_for_user(conn, user.id)
    print(f"\nSessions (latest {len(listed)}, newest first):")
    for session in listed:
        started, last = _local(session.started_at, zone), _local(session.last_message_at, zone)
        print(f"  {session.id:>5}  {started} to {last}  {_state(session, zone)}")
        if session.summary:
            print(f"         Summary: {session.summary}")
        if session.closed_at is None and session.rolling_summary:
            print(f"         Running notes: {session.rolling_summary}")
    facts = await memories.list_for_user(conn, user.id)
    print(f"\nFacts ({len(facts)}, most important first):")
    for fact in facts:
        print(f"  {fact.importance}  {fact.kind:<10}  {fact.text}")


async def close_now(conn: asyncpg.Connection, user: users.User) -> None:
    due = await sessions.make_due(conn, user.id)
    if due:
        print(
            f"{due} open session(s) of {masked(user.phone)} are due now. The worker closes "
            "them once the user has written nothing for two minutes."
        )
    else:
        print(f"{masked(user.phone)} has no open session.")


async def run(args: argparse.Namespace) -> int:
    settings = get_settings()
    if not settings.DATABASE_URL:
        print("DATABASE_URL is not set. Run: python -m scripts.init_env", file=sys.stderr)
        return 1
    conn = await asyncpg.connect(settings.DATABASE_URL, timeout=10)
    try:
        user = await users.find(conn, wa_user_id=None, phone=args.phone)
        if user is None:
            print("No user with that number.", file=sys.stderr)
            return 1
        if args.close_now:
            await close_now(conn, user)
        else:
            await show(conn, user)
        return 0
    finally:
        await conn.close()


def main() -> None:
    use_utf8_console()
    parser = argparse.ArgumentParser(description="Sessions and facts of one user.")
    parser.add_argument("--phone", type=phone_number, required=True, help="the user's number")
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--show", action="store_true", help="list sessions and facts")
    action.add_argument("--close-now", action="store_true", help="make the open session due")
    sys.exit(asyncio.run(run(parser.parse_args())))


if __name__ == "__main__":
    main()
