"""After the model API key is replaced: today's calls stop counting against the limits.

Usage:
    python -m scripts.new_api_key

The shared limiter counts a model's calls since the start of the quota day (midnight
Pacific time), whatever key made them. Google's limits belong to the Google Cloud
project, not to the key: only a key from another project comes with its own
allowance (a new key in the same project shares the old one's). For such a key,
those calls are set aside: they stay in llm_calls as records, under the model name
with " (earlier key)" appended. Run it once, right after the key in .env is changed,
and restart the worker. Uses DATABASE_URL from .env.
"""

import asyncio
import sys

import asyncpg

from app.core.config import get_settings
from app.db.repos import llm_calls
from app.integrations.llm_limiter import quota_day


async def run() -> int:
    settings = get_settings()
    if not settings.DATABASE_URL:
        print("DATABASE_URL is not set. Run: python -m scripts.init_env", file=sys.stderr)
        return 1
    conn = await asyncpg.connect(settings.DATABASE_URL, timeout=10)
    try:
        day_start, _ = quota_day(await llm_calls.database_time(conn))
        counts = await llm_calls.set_aside(conn, since=day_start)
    finally:
        await conn.close()
    if not counts:
        print("No calls this quota day: nothing to set aside.")
    for model, count in sorted(counts.items()):
        print(f"{model}: {count} call(s) of this quota day no longer count.")
    print("Restart the worker so it uses the new key.")
    return 0


def main() -> None:
    sys.exit(asyncio.run(run()))


if __name__ == "__main__":
    main()
