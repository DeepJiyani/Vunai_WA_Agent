"""Run the scripted eval conversations against one or more providers.

Usage:
    python -m scripts.run_evals                                   # Gemini, all scenarios
    python -m scripts.run_evals --tag gujarati short
    python -m scripts.run_evals --scenario gujlish-exam --model gemini-3.5-flash-lite
    python -m scripts.run_evals --judge gemini --judge-model gemini-4-hydrogen
    python -m scripts.run_evals --resume evals/results/20261130-101500
    python -m scripts.run_evals --providers claude openai --rpm 0  # when those keys exist

Calls are paced to --rpm (free-tier limits). When DATABASE_URL is set, every call
also goes through the shared limiter as an "eval" call and leaves 2 calls a minute
free for the chat. Results are saved after every conversation; if the provider's
daily quota runs out, continue later with --resume.

Gemini replies go through the agent loop with the tools declared, as users get them
(Phase 3); the memory tools work on a throwaway schema of the test database, one
user per conversation. --no-tools plays the conversations without tools.
--cache answers a request seen before from evals/cache, for a rerun of unchanged code.
"""

import argparse
import asyncio
import contextlib
import sys
from collections.abc import AsyncGenerator
from datetime import datetime
from pathlib import Path

import asyncpg

from app.agent.tools import default_registry
from app.bot.prompt_loader import SUPPORTED_PROVIDERS, load_prompt
from app.core.config import get_settings
from app.core.exceptions import AppException
from app.db.migrate import MigrationError, assert_schema_current
from app.db.pool import create_pool
from app.integrations.llm_limiter import LlmLimiter
from app.integrations.throttle import RateLimiter
from app.memory.embedder import Embedder
from app.services.ai_service import AIService
from evals.memory_runner import EvalLimiter, drop_leftover_schemas, throwaway_schema
from evals.report import load_results, write_results
from evals.runner import EvalTools, ScenarioRun, judge_label, judge_runs, run_provider
from evals.scenarios import Scenario, load_scenarios
from scripts._console import use_utf8_console

RESULTS_DIR = Path(__file__).resolve().parent.parent / "evals" / "results"
DEFAULT_PROVIDERS = ["gemini"]  # the only provider with an API key for now
DEFAULT_RPM = 10.0  # stays under the Gemini free tier's per-minute limit for Flash-Lite


def _select(scenarios: list[Scenario], ids: list[str], tags: list[str]) -> list[Scenario]:
    selected = [s for s in scenarios if (not ids or s.id in ids)]
    if tags:
        selected = [s for s in selected if set(tags) & set(s.tags)]
    return selected


def _is_done(run: ScenarioRun | None, model: str, prompt_version: str) -> bool:
    return (
        run is not None
        and run.complete
        and run.model == model
        and run.prompt_version == prompt_version
    )


@contextlib.asynccontextmanager
async def _shared_limiter() -> AsyncGenerator[LlmLimiter | None]:
    """The shared limiter when DATABASE_URL is set, else None (only --rpm paces calls).

    Every call counts as an eval call of no user: the users of the tools live in a
    throwaway schema, and their IDs mean nothing in the main database.
    """
    settings = get_settings()
    if not settings.DATABASE_URL:
        print("DATABASE_URL is not set: calls are paced by --rpm only.", flush=True)
        yield None
        return
    try:
        pool = await create_pool(settings.DATABASE_URL, app_name="wa_agent_evals", max_size=2)
    except (OSError, asyncpg.PostgresError) as exc:
        sys.exit(f"error: the database is not reachable ({exc}). Start it, or unset DATABASE_URL.")
    try:
        async with pool.acquire() as conn:
            await assert_schema_current(conn)
    except MigrationError as exc:
        await pool.close()
        sys.exit(f"error: {exc}")
    print("Calls go through the shared limiter as eval calls.", flush=True)
    try:
        yield EvalLimiter(pool, settings.LLM_LIMITS)
    finally:
        await pool.close()


@contextlib.asynccontextmanager
async def _tools(
    args: argparse.Namespace, shared: LlmLimiter | None
) -> AsyncGenerator[EvalTools | None]:
    """The tools on a throwaway schema, for Gemini runs without --no-tools."""
    settings = get_settings()
    if args.no_tools or args.providers != ["gemini"]:
        yield None
        return
    if shared is None or not settings.TEST_DATABASE_URL:
        sys.exit("error: the tools need DATABASE_URL and TEST_DATABASE_URL (or use --no-tools).")
    await drop_leftover_schemas(settings.TEST_DATABASE_URL)
    async with throwaway_schema(settings.TEST_DATABASE_URL) as (pool, _):
        client = AIService(settings).get_provider_client("gemini")
        embedder = Embedder(client, shared, settings.EMBEDDING_MODEL, settings.EMBEDDING_DIMENSIONS)
        print("Replies go through the agent loop with the tools declared.", flush=True)
        yield EvalTools(pool, default_registry(embedder))


async def _run(args: argparse.Namespace, scenarios: list[Scenario], out_dir: Path) -> bool:
    """Play pending scenarios, then judge. Returns False if a daily quota ran out."""
    async with _shared_limiter() as shared, _tools(args, shared) as tools:
        return await _run_with(args, scenarios, out_dir, shared, tools)


async def _run_with(
    args: argparse.Namespace,
    scenarios: list[Scenario],
    out_dir: Path,
    shared: LlmLimiter | None,
    tools: EvalTools | None = None,
) -> bool:
    label = judge_label(args.judge, args.judge_model) if args.judge else None
    # Keyed so that a re-run of a scenario replaces its earlier, incomplete result.
    runs = {(r.provider, r.scenario.id): r for r in load_results(out_dir, scenarios)}

    def save() -> None:
        write_results(list(runs.values()), out_dir, label)

    def record(run: ScenarioRun) -> None:
        runs[(run.provider, run.scenario.id)] = run
        save()

    finished = True
    for provider in args.providers:
        bundle = load_prompt(provider, args.model)
        pending = [
            s
            for s in scenarios
            if not _is_done(runs.get((provider, s.id)), bundle.settings.model, bundle.version)
        ]
        print(f"Running {len(pending)} of {len(scenarios)} scenarios on {provider}...", flush=True)
        limiter = RateLimiter(args.rpm)
        finished &= await run_provider(
            provider, pending, args.model, limiter, record, shared, tools, args.cache
        )

    if args.judge:
        print(f"Judging with {label}...", flush=True)
        limiter = RateLimiter(args.rpm)
        finished &= await judge_runs(
            list(runs.values()), args.judge, args.judge_model, limiter, save, shared
        )
    save()
    return finished


def main() -> None:
    parser = argparse.ArgumentParser(description="Evaluate the WhatsApp-bot prompts.")
    parser.add_argument(
        "--providers", nargs="+", choices=SUPPORTED_PROVIDERS, default=DEFAULT_PROVIDERS
    )
    parser.add_argument("--model", help="model override (only with a single provider)")
    parser.add_argument("--scenario", nargs="+", default=[], help="scenario ids to run")
    parser.add_argument("--tag", nargs="+", default=[], help="run scenarios with any of these tags")
    parser.add_argument("--judge", choices=SUPPORTED_PROVIDERS, help="provider for the LLM judge")
    parser.add_argument("--judge-model", help="judge model (must differ from the judged model)")
    parser.add_argument(
        "--rpm", type=float, default=DEFAULT_RPM, help="max calls per minute (0 = unlimited)"
    )
    parser.add_argument("--resume", type=Path, help="results folder of an unfinished run")
    parser.add_argument("--no-tools", action="store_true", help="play without the agent's tools")
    parser.add_argument("--cache", action="store_true", help="reuse saved answers (evals/cache)")
    args = parser.parse_args()

    if args.model and len(args.providers) != 1:
        parser.error("--model needs exactly one provider")
    if args.judge_model and not args.judge:
        parser.error("--judge-model needs --judge")
    if args.resume and not (args.resume / "results.json").is_file():
        parser.error(f"no results.json in {args.resume}")

    use_utf8_console()
    scenarios = _select(load_scenarios(), args.scenario, args.tag)
    if not scenarios:
        parser.error("no scenarios match the given --scenario/--tag filters")

    out_dir = args.resume or RESULTS_DIR / f"{datetime.now():%Y%m%d-%H%M%S}"
    try:
        finished = asyncio.run(_run(args, scenarios, out_dir))
    except AppException as exc:
        sys.exit(f"error: {exc.message}")

    runs = load_results(out_dir, scenarios)
    failed = sum(len(t.failed_checks) for r in runs for t in r.turns)
    errors = sum(bool(t.error) for r in runs for t in r.turns)
    print(f"Done: {len(runs)} conversations, {failed} failed checks, {errors} errors.")
    print(f"Report: {out_dir / 'report.md'}")
    if not finished:
        sys.exit(f"Daily quota reached. Continue later with: --resume {out_dir}")


if __name__ == "__main__":
    main()
