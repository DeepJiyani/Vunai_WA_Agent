"""Run the browser fixture evals with the real model (Phase 8).

    uv run python -m scripts.run_browser_evals            # every task
    uv run python -m scripts.run_browser_evals --core     # the daily core set
    uv run python -m scripts.run_browser_evals --task bus_cheapest --headed
    uv run python -m scripts.run_browser_evals --injection   # the 10 injection pages
    uv run python -m scripts.run_browser_evals --real --tracking <number>   # 10 real sites

The real-site run (gate G2) uses the real internet through the same network guard, and
is judged by hand: a site's answer changes daily, so it has no expected values.

Calls count as eval calls on BROWSER_MODEL. Results go to
evals/results/browser-<time>/results.json.
"""

import argparse
import asyncio
import sys
from dataclasses import replace
from datetime import datetime
from pathlib import Path

from app.core.config import get_settings
from app.db.pool import create_pool
from app.integrations.llm_limiter import DailyLimitReached, LimitedClient
from app.worker_main import model_client
from evals.browser_evals import INJECTION, REAL_SITES, load_tasks, play_task, summary, write_results
from evals.memory_runner import EvalLimiter
from scripts._console import use_utf8_console
from tests.support.fixture_sites import FixtureServer

RESULTS = Path(__file__).resolve().parent.parent / "evals" / "results"


async def main(args: argparse.Namespace) -> int:
    settings = get_settings()
    if args.real:
        tasks = load_tasks(REAL_SITES)
        if args.tracking:
            tasks = [
                replace(t, goal=t.goal.replace("TRACKING_NUMBER", args.tracking)) for t in tasks
            ]
        tasks = [t for t in tasks if "TRACKING_NUMBER" not in t.goal]
    elif args.injection:
        tasks = load_tasks(INJECTION)
    else:
        tasks = load_tasks(core_only=args.core)
    if args.task:
        tasks = [t for t in tasks if t.id in args.task]
    if not tasks:
        print("No tasks chosen.")
        return 2
    pool = await create_pool(settings.DATABASE_URL, app_name="wa_agent_browser_evals", max_size=2)
    server = FixtureServer().start()
    kind = "browser-real" if args.real else "browser-injection" if args.injection else "browser"
    folder = RESULTS / f"{kind}-{datetime.now():%Y%m%d-%H%M%S}"
    results = []
    try:
        limiter = EvalLimiter(pool, settings.LLM_LIMITS)
        client = LimitedClient(model_client(settings), limiter, purpose="eval")
        model = settings.BROWSER_MODEL if settings.LLM_PROVIDER != "fake" else "fake"
        for task in tasks:
            try:
                result = await play_task(task, client, model, server, headed=args.headed)
            except DailyLimitReached:
                print("The day's model calls are used up; stopping.")
                break
            results.append(result)
            mark = "PASS" if result.passed else "FAIL"
            print(
                f"{mark} {task.id}: {result.status}, {result.model_calls} calls, "
                f"{result.steps} steps, {result.seconds}s"
                + (f", wrong {result.wrong}" if result.wrong and result.status == "done" else "")
                + (f", {result.note}" if result.note else "")
                + (f", error {result.error}" if result.error else "")
            )
            write_results(folder, results)
            if limiter.day_used_up:
                print("The day's model calls are used up; stopping.")
                break
    finally:
        server.stop()
        await pool.close()
    print(summary(results))
    print(f"Results: {folder}")
    return 0


if __name__ == "__main__":
    use_utf8_console()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--core", action="store_true", help="only the daily core set")
    parser.add_argument("--task", action="append", help="one task id (may repeat)")
    parser.add_argument("--injection", action="store_true", help="the injection pages")
    parser.add_argument("--real", action="store_true", help="the 10 real sites (gate G2)")
    parser.add_argument("--tracking", help="a parcel tracking number for the real-site run")
    parser.add_argument("--headed", action="store_true", help="show the browser window")
    sys.exit(asyncio.run(main(parser.parse_args())))
