"""Run the scripted eval conversations against one or more providers.

Usage:
    python -m scripts.run_evals                                   # Gemini, all scenarios
    python -m scripts.run_evals --tag gujarati short
    python -m scripts.run_evals --scenario gujlish-exam --model gemini-3.5-flash-lite
    python -m scripts.run_evals --judge gemini --judge-model gemini-4-hydrogen
    python -m scripts.run_evals --resume evals/results/20261130-101500
    python -m scripts.run_evals --providers claude openai --rpm 0  # when those keys exist

Calls are paced to --rpm (free-tier limits). Results are saved after every
conversation; if the daily quota runs out, continue later with --resume.
"""

import argparse
import asyncio
import sys
from datetime import datetime
from pathlib import Path

from app.bot.prompt_loader import SUPPORTED_PROVIDERS, load_prompt
from app.core.exceptions import AppException
from app.integrations.throttle import RateLimiter
from evals.report import load_results, write_results
from evals.runner import ScenarioRun, judge_label, judge_runs, run_provider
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


async def _run(args: argparse.Namespace, scenarios: list[Scenario], out_dir: Path) -> bool:
    """Play pending scenarios, then judge. Returns False if a daily quota ran out."""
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
        finished &= await run_provider(provider, pending, args.model, limiter, record)

    if args.judge:
        print(f"Judging with {label}...", flush=True)
        limiter = RateLimiter(args.rpm)
        finished &= await judge_runs(
            list(runs.values()), args.judge, args.judge_model, limiter, save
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
