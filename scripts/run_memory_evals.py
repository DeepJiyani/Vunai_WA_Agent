"""Run the memory evals (evals/memory/*.yaml) with the real model.

Usage:
    python -m scripts.run_memory_evals
    python -m scripts.run_memory_evals --scenario mem-two-users mem-moved-city
    python -m scripts.run_memory_evals --resume evals/results/memory-20261216-101500

Each scenario plays its users' sessions through the real turn and close code, in a
throwaway schema of the test database (TEST_DATABASE_URL), and checks the replies and
what was stored. Every model call is counted as an eval call in the main database
(DATABASE_URL), so evals keep to 70% of a model's day and chat always has calls left.
A scenario takes about 6 calls. Results are saved after every scenario; if the day's
eval calls run out, continue later with --resume.

The report prints what users said and what was stored, by design: the users are
scripted.
"""

import argparse
import asyncio
import sys
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import asyncpg

from app.core.config import Settings, get_settings
from app.db.migrate import MigrationError, assert_schema_current
from app.db.pool import create_pool
from app.integrations.fake_client import FAKE_MODEL
from evals.memory_report import load_results, totals, write_results
from evals.memory_runner import (
    DayUsedUp,
    EvalError,
    EvalLimiter,
    drop_leftover_schemas,
    run_memory_scenario,
)
from evals.memory_scenarios import load_memory_scenarios
from scripts._console import use_utf8_console

RESULTS_DIR = Path(__file__).resolve().parent.parent / "evals" / "results"
TIMEZONE = ZoneInfo("Asia/Kolkata")  # the users' time zone; dates in scenarios count from it


async def run(args: argparse.Namespace, settings: Settings, out_dir: Path) -> bool:
    """Play the scenarios that have no finished result yet. False if the day ran out."""
    today = datetime.now(TIMEZONE).date()
    scenarios = [
        s for s in load_memory_scenarios(today) if not args.scenario or s.id in args.scenario
    ]
    if not scenarios:
        sys.exit("error: no scenario matches --scenario")
    model = FAKE_MODEL if settings.LLM_PROVIDER == "fake" else settings.AGENT_MODEL
    results = {r.scenario: r for r in load_results(out_dir)}
    pending = [
        s
        for s in scenarios
        if not (s.id in results and results[s.id].complete and results[s.id].model == model)
    ]
    print(f"Running {len(pending)} of {len(scenarios)} scenarios on {model}...", flush=True)

    dropped = await drop_leftover_schemas(settings.TEST_DATABASE_URL)
    if dropped:
        print(f"Dropped {dropped} schema(s) an earlier run left behind.", flush=True)
    pool = await create_pool(settings.DATABASE_URL, app_name="wa_agent_memory_evals", max_size=2)
    try:
        async with pool.acquire() as conn:
            await assert_schema_current(conn)
        limiter = EvalLimiter(pool, settings.LLM_LIMITS)
        for scenario in pending:
            try:
                result = await run_memory_scenario(
                    settings.TEST_DATABASE_URL, settings, limiter, scenario
                )
            except DayUsedUp:
                print("The evals' share of today's model calls is used up.", flush=True)
                return False
            results[scenario.id] = result
            write_results(list(results.values()), out_dir)
            counts = totals([result])
            status = result.error or (
                f"recall {counts.recall[0]}/{counts.recall[1]}, "
                f"absent {counts.absent[0]}/{counts.absent[1]}, "
                f"script {counts.script[0]}/{counts.script[1]}"
            )
            print(f"  {scenario.id}: {status}", flush=True)
    finally:
        await pool.close()
    return True


def main() -> None:
    parser = argparse.ArgumentParser(description="Run the memory evals with the real model.")
    parser.add_argument("--scenario", nargs="+", default=[], help="scenario ids to run")
    parser.add_argument("--resume", type=Path, help="results folder of an unfinished run")
    args = parser.parse_args()
    if args.resume and not (args.resume / "results.json").is_file():
        parser.error(f"no results.json in {args.resume}")

    use_utf8_console()
    settings = get_settings()
    if not settings.DATABASE_URL or not settings.TEST_DATABASE_URL:
        sys.exit("error: DATABASE_URL and TEST_DATABASE_URL must be set (scripts.init_env).")
    out_dir = args.resume or RESULTS_DIR / f"memory-{datetime.now():%Y%m%d-%H%M%S}"
    try:
        finished = asyncio.run(run(args, settings, out_dir))
    except (EvalError, MigrationError) as exc:
        sys.exit(f"error: {exc}")
    except (OSError, asyncpg.PostgresError) as exc:
        sys.exit(f"error: the database is not reachable ({exc}). Run: docker compose up -d --wait")

    total = totals(load_results(out_dir))
    print(
        f"Done: recall {total.recall[0]}/{total.recall[1]}, absent {total.absent[0]}/"
        f"{total.absent[1]}, script {total.script[0]}/{total.script[1]}, "
        f"{total.errors} scenario(s) with an error. Gate G6 "
        f"{'passed' if total.passed else 'not passed'}."
    )
    print(f"Report: {out_dir / 'report.md'}")
    if not finished:
        sys.exit(f"Continue later with: --resume {out_dir}")


if __name__ == "__main__":
    main()
