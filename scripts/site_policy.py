"""The browser's site policies (Phase 8): list them, or set one.

Usage:
    python -m scripts.site_policy --list
    python -m scripts.site_policy --set redbus.in read_only --note "checked 12 Dec"

Policies: full, read_only (the default for any site not listed), assist (never browsed:
the user gets a link) and blocked (never browsed, never linked). A policy covers the
site and every site under it (``sbi.co.in`` covers ``www.sbi.co.in``). There is no chat
command for this on purpose.
"""

import argparse
import asyncio
import sys
from typing import cast

from app.browser.sites import normal_site
from app.core.config import get_settings
from app.db.pool import create_pool
from app.db.repos import browser
from app.db.repos.browser import Policy
from scripts._console import use_utf8_console

POLICIES = ("full", "read_only", "assist", "blocked")


async def main(args: argparse.Namespace) -> int:
    pool = await create_pool(get_settings().DATABASE_URL, app_name="wa_agent_admin", max_size=1)
    try:
        async with pool.acquire() as conn:
            if args.set:
                site = normal_site(args.set[0])
                if not site:
                    print(f"Not a site name: {args.set[0]}")
                    return 2
                await browser.set_policy(conn, site, cast(Policy, args.set[1]), args.note)
                print(f"{site}: {args.set[1]}")
            for site, policy, note in await browser.list_policies(conn):
                print(f"{policy:10} {site}" + (f"  ({note})" if note else ""))
    finally:
        await pool.close()
    return 0


if __name__ == "__main__":
    use_utf8_console()
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--list", action="store_true", help="list every policy")
    group.add_argument("--set", nargs=2, metavar=("SITE", "POLICY"), help="set one policy")
    parser.add_argument("--note", default=None, help="why (200 characters at most)")
    parsed = parser.parse_args()
    if parsed.set and parsed.set[1] not in POLICIES:
        parser.error(f"POLICY is one of {', '.join(POLICIES)}")
    sys.exit(asyncio.run(main(parsed)))
