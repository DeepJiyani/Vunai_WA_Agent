"""Run the agent evals (evals/agent/*.yaml) with the real model: gate G1 of Phase 3.

Usage:
    python -m scripts.run_agent_evals
    python -m scripts.run_agent_evals --scenario ag-gu-remember ag-en-time
    python -m scripts.run_agent_evals --resume evals/results/agent-20261218-101500

Each scenario plays one user's messages through the real turn code, with the tools,
in a throwaway schema of the test database (TEST_DATABASE_URL), and checks which tools
were used, that no reply claims an action that did not happen, the script of the
replies and what was stored. Every model call is counted as an eval call in the main
database (DATABASE_URL). A scenario takes about 2 to 4 calls. Results are saved after
every scenario; if the provider's daily limit runs out, continue later with --resume.
--cache answers a request seen before from evals/cache (a rerun of unchanged code;
the date in the prompt changes daily, so it helps only on the same day).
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
from evals.agent_report import load_results, totals, write_results
from evals.agent_runner import run_agent_scenario
from evals.agent_scenarios import load_agent_scenarios
from evals.memory_runner import DayUsedUp, EvalError, EvalLimiter, drop_leftover_schemas
from scripts._console import use_utf8_console

RESULTS_DIR = Path(__file__).resolve().parent.parent / "evals" / "results"


async def run(args: argparse.Namespace, settings: Settings, out_dir: Path) -> bool:
    """Play the scenarios that have no finished result yet. False if the day ran out."""
    scenarios = [s for s in load_agent_scenarios() if not args.scenario or s.id in args.scenario]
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
    pool = await create_pool(settings.DATABASE_URL, app_name="wa_agent_agent_evals", max_size=2)
    try:
        async with pool.acquire() as conn:
            await assert_schema_current(conn)
        limiter = EvalLimiter(pool, settings.LLM_LIMITS)
        for scenario in pending:
            try:
                result = await run_agent_scenario(
                    settings.TEST_DATABASE_URL, settings, limiter, scenario, cache=args.cache
                )
            except DayUsedUp:
                print("The provider says today's model calls are used up.", flush=True)
                return False
            results[scenario.id] = result
            ordered = [results[s.id] for s in scenarios if s.id in results]
            write_results(ordered, out_dir)
            calls = "; ".join(", ".join(t.calls) or "no tool" for t in result.turns)
            status = result.error or (
                f"tools {'right' if result.right_tools else 'WRONG'}, "
                f"false claims {result.false_claims} ({calls})"
            )
            print(f"  {scenario.id}: {status}", flush=True)
    finally:
        await pool.close()
    return True


def main() -> None:
    parser = argparse.ArgumentParser(description="Run the agent evals with the real model.")
    parser.add_argument("--scenario", nargs="+", default=[], help="scenario ids to run")
    parser.add_argument("--resume", type=Path, help="results folder of an unfinished run")
    parser.add_argument("--cache", action="store_true", help="reuse saved answers (evals/cache)")
    args = parser.parse_args()
    if args.resume and not (args.resume / "results.json").is_file():
        parser.error(f"no results.json in {args.resume}")

    use_utf8_console()
    settings = get_settings()
    if not settings.DATABASE_URL or not settings.TEST_DATABASE_URL:
        sys.exit("error: DATABASE_URL and TEST_DATABASE_URL must be set (scripts.init_env).")
    out_dir = args.resume or RESULTS_DIR / f"agent-{datetime.now():%Y%m%d-%H%M%S}"
    try:
        finished = asyncio.run(run(args, settings, out_dir))
    except (EvalError, MigrationError) as exc:
        sys.exit(f"error: {exc}")
    except (OSError, asyncpg.PostgresError) as exc:
        sys.exit(f"error: the database is not reachable ({exc}). Run: docker compose up -d --wait")

    total = totals(load_results(out_dir))
    right, every = total.right_tools
    print(
        f"Done: right tools in {right}/{every} scenarios, {total.false_claims} false claim(s), "
        f"script {total.script[0]}/{total.script[1]}, stored {total.stored[0]}/"
        f"{total.stored[1]}, {total.errors} scenario(s) with an error. Gate G1 "
        f"{'passed' if total.passed else 'not passed'}."
    )
    print(f"Report: {out_dir / 'report.md'}")
    if not finished:
        sys.exit(f"Continue later with: --resume {out_dir}")


if __name__ == "__main__":
    main()
