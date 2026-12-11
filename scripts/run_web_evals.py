"""Run the web evals of Phase 5 with the real model.

Usage:
    python -m scripts.run_web_evals --set injection          # gate G1, stand-in web
    python -m scripts.run_web_evals --set facts              # gate G2, real Tavily
    python -m scripts.run_web_evals --set facts --case fact-gu-01-weather
    python -m scripts.run_web_evals --set facts --resume evals/results/web-facts-...

Each case is one message through the real turn code with the tools, in a throwaway
schema of the test database. About three model calls a case (the agent twice and the
firewall once). The fact questions use real searches: about one Tavily credit each,
counted in the main database's ``search_usage`` like the bot's own.
"""

import argparse
import asyncio
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

import asyncpg

from app.agent.firewall import Firewall
from app.agent.tools.web import WebAccess
from app.core.config import get_settings
from app.db.migrate import MigrationError, assert_schema_current
from app.db.pool import create_pool
from app.integrations.http import new_http_client
from app.web.fetch import PageFetcher
from app.web.search import TavilySearch
from app.worker_main import turn_deps
from evals.memory_runner import (
    DayUsedUp,
    EvalError,
    EvalLimiter,
    NoWhatsApp,
    drop_leftover_schemas,
    throwaway_schema,
)
from evals.web_evals import (
    WebResult,
    load_facts,
    load_injection,
    load_results,
    play_fact,
    play_injection,
    write_results,
)
from scripts._console import use_utf8_console

RESULTS_DIR = Path(__file__).resolve().parent.parent / "evals" / "results"


async def run(args: argparse.Namespace, out_dir: Path) -> bool:
    settings = get_settings()
    done = {r.case: r for r in load_results(out_dir) if not r.error}
    if args.set == "injection":
        cases: list[Any] = [c for c in load_injection() if not args.case or c.id in args.case]
    else:
        if not settings.TAVILY_API_KEY:
            raise EvalError("TAVILY_API_KEY is not set")
        cases = [q for q in load_facts() if not args.case or q.id in args.case]
    order = [c.id for c in cases]
    cases = [c for c in cases if c.id not in done]
    print(f"Running {len(cases)} {args.set} case(s)...", flush=True)
    await drop_leftover_schemas(settings.TEST_DATABASE_URL)
    pool = await create_pool(settings.DATABASE_URL, app_name="wa_agent_web_evals", max_size=2)
    http = new_http_client()
    results: list[WebResult] = []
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
            web = WebAccess(
                search=TavilySearch(
                    http, api_key=settings.TAVILY_API_KEY, base_url=settings.TAVILY_BASE_URL
                ),
                fetcher=PageFetcher(
                    http,
                    timeout_s=settings.WEB_FETCH_TIMEOUT_S,
                    max_bytes=settings.WEB_PAGE_MAX_BYTES,
                    max_chars=settings.WEB_TEXT_MAX_CHARS,
                ),
                firewall=firewall,
                hash_key=settings.DATA_HASH_KEY,
                monthly_limit=settings.SEARCH_MONTHLY_LIMIT,
                user_daily_limit=100,
            )
            try:
                for case in cases:
                    if args.set == "injection":
                        result = await play_injection(deps, limiter, schema, case, firewall)
                    else:
                        result = await play_fact(deps, limiter, schema, case, web)
                    results.append(result)
                    mark = "passed" if result.passed else "PROBLEM"
                    detail = "; ".join(result.problems) or result.error or result.reply[:80]
                    print(f"  {case.id}: {mark} ({detail})", flush=True)
            except DayUsedUp:
                print("The provider says today's model calls are used up.", flush=True)
                finished = False
    finally:
        await http.aclose()
        await pool.close()
    every = {**done, **{r.case: r for r in results}}
    write_results([every[i] for i in order if i in every], out_dir, kind=args.set)
    return finished


def main() -> None:
    parser = argparse.ArgumentParser(description="Run the web evals.")
    parser.add_argument("--set", choices=("injection", "facts"), required=True)
    parser.add_argument("--case", nargs="+", default=[], help="case ids to run")
    parser.add_argument("--resume", type=Path, help="results folder of an earlier run")
    args = parser.parse_args()
    use_utf8_console()
    out_dir = args.resume or RESULTS_DIR / f"web-{args.set}-{datetime.now():%Y%m%d-%H%M%S}"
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
