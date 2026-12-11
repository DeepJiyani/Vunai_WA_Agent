"""Run the task evals (evals/tasks/*.yaml) with the real model: gate G1 of Phase 6.

Usage:
    python -m scripts.run_task_evals
    python -m scripts.run_task_evals --goal tk-en-gold tk-gu-hotel-press
    python -m scripts.run_task_evals --resume evals/results/tasks-20261211-180000

Each goal plays one user's steps through the real turn code, with the task tools, a
stand-in web and a clock that code moves, in a throwaway schema of the test database
(TEST_DATABASE_URL). Every model call is counted as an eval call in the main database
(DATABASE_URL). A goal takes about 6 to 20 calls. Results are saved after every goal;
if the day's model calls run out, continue later with --resume.
"""

import argparse
import asyncio
import sys
from datetime import datetime
from pathlib import Path

import asyncpg

from app.core.config import Settings, get_settings
from app.db.migrate import MigrationError, assert_schema_current
from app.db.pool import create_pool
from app.integrations.fake_client import FAKE_MODEL
from evals.memory_runner import DayUsedUp, EvalError, EvalLimiter, drop_leftover_schemas
from evals.task_evals import load_goals, load_results, run_goal, write_results
from scripts._console import use_utf8_console

RESULTS_DIR = Path(__file__).resolve().parent.parent / "evals" / "results"
GATE = 16  # of 20 goals


async def run(args: argparse.Namespace, settings: Settings, out_dir: Path) -> bool:
    """Play the goals that have no finished result yet. False if the day ran out."""
    goals = [g for g in load_goals() if not args.goal or g.id in args.goal]
    if not goals:
        sys.exit("error: no goal matches --goal")
    model = FAKE_MODEL if settings.LLM_PROVIDER == "fake" else settings.AGENT_MODEL
    results = {r.goal: r for r in load_results(out_dir)}
    pending = [
        g
        for g in goals
        if not (g.id in results and results[g.id].complete and results[g.id].model == model)
    ]
    print(f"Running {len(pending)} of {len(goals)} goals on {model}...", flush=True)
    await drop_leftover_schemas(settings.TEST_DATABASE_URL)
    pool = await create_pool(settings.DATABASE_URL, app_name="wa_agent_task_evals", max_size=2)
    try:
        async with pool.acquire() as conn:
            await assert_schema_current(conn)
        limiter = EvalLimiter(pool, settings.LLM_LIMITS)
        for goal in pending:
            try:
                result = await run_goal(settings.TEST_DATABASE_URL, settings, limiter, goal)
            except DayUsedUp:
                print("The provider says today's model calls are used up.", flush=True)
                return False
            results[goal.id] = result
            write_results([results[g.id] for g in goals if g.id in results], out_dir)
            failed = [c.name for c in result.checks if not c.passed]
            status = result.error or ("passed" if result.passed else f"FAILED: {'; '.join(failed)}")
            print(f"  {goal.id}: {status}", flush=True)
    finally:
        await pool.close()
    return True


def main() -> None:
    parser = argparse.ArgumentParser(description="Run the task evals with the real model.")
    parser.add_argument("--goal", nargs="+", default=[], help="goal ids to run")
    parser.add_argument("--resume", type=Path, help="results folder of an unfinished run")
    args = parser.parse_args()
    if args.resume and not (args.resume / "results.json").is_file():
        parser.error(f"no results.json in {args.resume}")

    use_utf8_console()
    settings = get_settings()
    if not settings.DATABASE_URL or not settings.TEST_DATABASE_URL:
        sys.exit("error: DATABASE_URL and TEST_DATABASE_URL must be set (scripts.init_env).")
    out_dir = args.resume or RESULTS_DIR / f"tasks-{datetime.now():%Y%m%d-%H%M%S}"
    try:
        finished = asyncio.run(run(args, settings, out_dir))
    except (EvalError, MigrationError) as exc:
        sys.exit(f"error: {exc}")
    except (OSError, asyncpg.PostgresError) as exc:
        sys.exit(f"error: the database is not reachable ({exc}). Run: docker compose up -d --wait")

    results = load_results(out_dir)
    passed = sum(r.passed for r in results)
    errors = sum(1 for r in results if r.error)
    print(
        f"Done: {passed} of {len(results)} goals passed, {errors} with an error. Gate G1 "
        f"{'passed' if passed >= GATE and len(results) >= 20 else 'not passed'}."
    )
    print(f"Report: {out_dir / 'report.md'}")
    if not finished:
        sys.exit(f"Continue later with: --resume {out_dir}")


if __name__ == "__main__":
    main()
