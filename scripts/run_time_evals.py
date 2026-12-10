"""Run the time-phrase evals (evals/reminders/*.yaml) with the real model: gate G2.

Usage:
    python -m scripts.run_time_evals
    python -m scripts.run_time_evals --phrase en-01 gu-16
    python -m scripts.run_time_evals --resume evals/results/time-20261210-200000

Every phrase is said once through the real turn code with the tools, in a throwaway
schema of the test database, with the clock fixed at Thursday 10 December 2026,
7:30 PM IST; then the reminders it set are compared with the expected one. About two
model calls a phrase. Every call is an eval call of the main database's limiter.
"""

import argparse
import asyncio
import sys
from datetime import datetime
from pathlib import Path

import asyncpg

from app.core.config import get_settings
from app.db.migrate import MigrationError, assert_schema_current
from app.db.pool import create_pool
from app.worker_main import turn_deps
from evals.memory_runner import (
    DayUsedUp,
    EvalError,
    EvalLimiter,
    NoWhatsApp,
    drop_leftover_schemas,
    throwaway_schema,
)
from evals.time_evals import TimePlay, load_phrases, load_results, time_deps, totals, write_results
from scripts._console import use_utf8_console

RESULTS_DIR = Path(__file__).resolve().parent.parent / "evals" / "results"


async def run(args: argparse.Namespace, out_dir: Path) -> bool:
    settings = get_settings()
    done = {r.phrase: r for r in load_results(out_dir) if not r.error}
    phrases = [
        p for p in load_phrases() if (not args.phrase or p.id in args.phrase) and p.id not in done
    ]
    print(f"Running {len(phrases)} phrases...", flush=True)
    await drop_leftover_schemas(settings.TEST_DATABASE_URL)
    pool = await create_pool(settings.DATABASE_URL, app_name="wa_agent_time_evals", max_size=2)
    finished = True
    try:
        async with pool.acquire() as conn:
            await assert_schema_current(conn)
        limiter = EvalLimiter(pool, settings.LLM_LIMITS)
        async with throwaway_schema(settings.TEST_DATABASE_URL) as (schema_pool, schema):
            deps = time_deps(turn_deps(settings, schema_pool, NoWhatsApp()), limiter)
            try:
                results = await TimePlay(deps, schema).play(phrases)
            except DayUsedUp:
                print("The provider says today's model calls are used up.", flush=True)
                results, finished = [], False
    finally:
        await pool.close()
    every = {**done, **{r.phrase: r for r in results}}
    order = [p.id for p in load_phrases()]
    write_results([every[i] for i in order if i in every], out_dir)
    return finished


def main() -> None:
    parser = argparse.ArgumentParser(description="Run the time-phrase evals.")
    parser.add_argument("--phrase", nargs="+", default=[], help="phrase ids to run")
    parser.add_argument("--resume", type=Path, help="results folder of an earlier run")
    args = parser.parse_args()
    use_utf8_console()
    out_dir = args.resume or RESULTS_DIR / f"time-{datetime.now():%Y%m%d-%H%M%S}"
    try:
        finished = asyncio.run(run(args, out_dir))
    except (EvalError, MigrationError) as exc:
        sys.exit(f"error: {exc}")
    except (OSError, asyncpg.PostgresError) as exc:
        sys.exit(f"error: the database is not reachable ({exc})")
    total = totals(load_results(out_dir))
    print(
        f"Done: right {total.right[0]}/{total.right[1]}, ambiguous asked "
        f"{total.asked[0]}/{total.asked[1]}, {total.errors} error(s). "
        f"Gate G2 {'passed' if total.passed else 'not passed'}."
    )
    print(f"Report: {out_dir / 'report.md'}")
    if not finished:
        sys.exit(f"Continue later with: --resume {out_dir}")


if __name__ == "__main__":
    main()
