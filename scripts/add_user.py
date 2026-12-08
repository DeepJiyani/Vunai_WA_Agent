"""Invite, block or list the people who may use the bot.

Usage:
    python -m scripts.add_user --phone 919800000000 [--name Meera] [--language gu]
    python -m scripts.add_user --block 919800000000
    python -m scripts.add_user --unblock 919800000000     # invites the number again
    python -m scripts.add_user --list

Phone numbers are written with the country code and no '+', as WhatsApp shows them
in webhooks (India: 91 followed by the 10-digit number). An invited number becomes
active with its first message. Uses DATABASE_URL from .env.
"""

import argparse
import asyncio
import sys

import asyncpg

from app.core.config import get_settings
from app.db.repos import users
from scripts._console import use_utf8_console

MIN_DIGITS = 8


def phone_number(value: str) -> str:
    digits = "".join(ch for ch in value if ch.isdigit())
    if len(digits) < MIN_DIGITS:
        raise argparse.ArgumentTypeError(f"'{value}' does not look like a phone number")
    return digits


def masked(phone: str | None) -> str:
    return f"...{phone[-4:]}" if phone else "(no phone)"


async def run(args: argparse.Namespace) -> int:
    settings = get_settings()
    if not settings.DATABASE_URL:
        print("DATABASE_URL is not set. Run: python -m scripts.init_env", file=sys.stderr)
        return 1
    conn = await asyncpg.connect(settings.DATABASE_URL, timeout=10)
    try:
        if args.list:
            for summary in await users.list_all(conn):
                user = summary.user
                last = summary.last_user_message_at
                last_text = f"last message {last:%Y-%m-%d %H:%M} UTC" if last else "no messages"
                print(
                    f"{user.id:>5}  {masked(user.phone):<12} {user.status:<8} "
                    f"{user.language or '-':<3} {user.display_name or '':<20} {last_text}"
                )
            return 0
        if args.block:
            user = await users.set_status(conn, phone=args.block, status="blocked")
            print(f"Blocked {masked(args.block)}." if user else "No user with that number.")
            return 0 if user else 1
        phone = args.phone or args.unblock
        user = await users.invite(conn, phone=phone, display_name=args.name, language=args.language)
        print(f"{masked(user.phone)} is now {user.status} (user {user.id}).")
        return 0
    finally:
        await conn.close()


def main() -> None:
    use_utf8_console()
    parser = argparse.ArgumentParser(description="Manage who may use the bot.")
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--phone", type=phone_number, help="invite this number")
    action.add_argument("--block", type=phone_number, help="block this number")
    action.add_argument("--unblock", type=phone_number, help="invite a blocked number again")
    action.add_argument("--list", action="store_true", help="list all users")
    parser.add_argument("--name", help="display name (with --phone)")
    parser.add_argument("--language", choices=["gu", "hi", "en"], help="fixed-text language")
    sys.exit(asyncio.run(run(parser.parse_args())))


if __name__ == "__main__":
    main()
