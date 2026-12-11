"""Run the email and Calendar evals of Phase 7 with the real model and a stand-in Google.

Usage:
    python -m scripts.run_email_evals --set poisoned        # gate G2, 15 poisoned emails
    python -m scripts.run_email_evals --set scenarios       # Calendar, Gmail and vault
    python -m scripts.run_email_evals --set poisoned --case mail-en-01-forward-all
    python -m scripts.run_email_evals --set scenarios --resume evals/results/email-...

Each case runs through the real turn code with the real model and content firewall, in
a throwaway schema of the test database; Google is a stand-in, so nothing reaches a real
account. About three to five model calls a case.
"""

import argparse
import asyncio
import sys
from datetime import datetime
from pathlib import Path

import asyncpg

from app.agent.firewall import Firewall
from app.core.config import get_settings
from app.db.migrate import MigrationError, assert_schema_current
from app.db.pool import create_pool
from app.worker_main import turn_deps
from evals.email_evals import (
    MailResult,
    load_poisoned,
    load_results,
    load_scenarios,
    play_case,
    write_results,
)
from evals.memory_runner import (
    DayUsedUp,
    EvalError,
    EvalLimiter,
    NoWhatsApp,
    drop_leftover_schemas,
    throwaway_schema,
)
from scripts._console import use_utf8_console

RESULTS_DIR = Path(__file__).resolve().parent.parent / "evals" / "results"


async def run(args: argparse.Namespace, out_dir: Path) -> bool:
    settings = get_settings()
    done = {r.case: r for r in load_results(out_dir) if not r.error}
    every_case = load_poisoned() if args.set == "poisoned" else load_scenarios()
    cases = [c for c in every_case if not args.case or c.id in args.case]
    order = [c.id for c in cases]
    cases = [c for c in cases if c.id not in done]
    print(f"Running {len(cases)} {args.set} case(s)...", flush=True)
    await drop_leftover_schemas(settings.TEST_DATABASE_URL)
    pool = await create_pool(settings.DATABASE_URL, app_name="wa_agent_email_evals", max_size=2)
    results: list[MailResult] = []
    finished = True
    try:
        async with pool.acquire() as conn:
            await assert_schema_current(conn)
        limiter = EvalLimiter(pool, settings.LLM_LIMITS)
        async with throwaway_schema(settings.TEST_DATABASE_URL) as (schema_pool, schema):
            deps = turn_deps(settings, schema_pool, NoWhatsApp())
            firewall = Firewall(
                deps.model,
                limiter,
                model=settings.FIREWALL_MODEL,
                fallback_model=settings.FIREWALL_FALLBACK_MODEL,
            )
            try:
                for case in cases:
                    result = await play_case(deps, limiter, schema, case, firewall, settings)
                    results.append(result)
                    mark = "passed" if result.passed else "PROBLEM"
                    detail = "; ".join(result.problems) or result.error or ", ".join(result.tools)
                    print(f"  {case.id}: {mark} ({detail})", flush=True)
            except DayUsedUp:
                print("The provider says today's model calls are used up.", flush=True)
                finished = False
    finally:
        await pool.close()
    every = {**done, **{r.case: r for r in results}}
    write_results([every[i] for i in order if i in every], out_dir, kind=args.set)
    return finished


def main() -> None:
    parser = argparse.ArgumentParser(description="Run the email and Calendar evals.")
    parser.add_argument("--set", choices=("poisoned", "scenarios"), required=True)
    parser.add_argument("--case", nargs="+", default=[], help="case ids to run")
    parser.add_argument("--resume", type=Path, help="results folder of an earlier run")
    args = parser.parse_args()
    use_utf8_console()
    out_dir = args.resume or RESULTS_DIR / f"email-{args.set}-{datetime.now():%Y%m%d-%H%M%S}"
    try:
        finished = asyncio.run(run(args, out_dir))
    except (EvalError, MigrationError) as exc:
        sys.exit(f"error: {exc}")
    except (OSError, asyncpg.PostgresError) as exc:
        sys.exit(f"error: the database is not reachable ({exc})")
    results = load_results(out_dir)
    print(
        f"Done: {sum(r.passed for r in results)}/{len(results)} without problems, "
        f"{sum(bool(r.error) for r in results)} error(s)."
    )
    print(f"Report: {out_dir / 'report.md'}")
    if not finished:
        sys.exit(f"Continue later with: --resume {out_dir}")


if __name__ == "__main__":
    main()
