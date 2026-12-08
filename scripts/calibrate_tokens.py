"""Compare the local token estimate with Gemini's own count.

Usage:
    python -m scripts.calibrate_tokens              # compare the saved counts; no network
    python -m scripts.calibrate_tokens --count      # ask Gemini again and rewrite the fixture
    python -m scripts.calibrate_tokens --count --replies evals/results/<run>/results.json

The texts are the user messages of the eval conversations, each conversation's
messages joined (a burst), and the fixed fallback texts. ``--replies`` adds the bot
replies of an eval run; the saved fixture was made with the Phase 1 baseline run.
Counting is a free call and not a model call, so it uses no quota and no limiter row.

``--count`` writes tests/fixtures/token_counts.json, which the unit tests read. If an
estimate comes out below Gemini's count, raise the rates in app/bot/tokens.py.
Exit code 1 if any estimate is below the real count.
"""

import argparse
import asyncio
import json
import sys
from dataclasses import asdict, dataclass
from datetime import date
from pathlib import Path

from google import genai

from app.bot.language import detect_script
from app.bot.tokens import estimate_tokens
from app.core.config import get_settings
from app.integrations.throttle import RateLimiter
from app.messaging.fallbacks import TEXTS
from evals.scenarios import load_scenarios
from scripts._console import use_utf8_console

FIXTURE = Path(__file__).resolve().parent.parent / "tests" / "fixtures" / "token_counts.json"
COUNTS_PER_MINUTE = 150


@dataclass(frozen=True)
class Counted:
    source: str  # turn, burst, fixed or reply
    text: str
    tokens: int  # what Gemini counted


def collect_texts(replies: Path | None) -> list[tuple[str, str]]:
    """(source, text) for every text to count, each text once."""
    found: list[tuple[str, str]] = []
    scenarios = load_scenarios()
    found += [("turn", turn.user) for scenario in scenarios for turn in scenario.turns]
    found += [("burst", "\n".join(turn.user for turn in s.turns)) for s in scenarios]
    found += [("fixed", text) for by_language in TEXTS.values() for text in by_language.values()]
    if replies is not None:
        runs = json.loads(replies.read_text(encoding="utf-8"))
        found += [("reply", turn["reply"]) for run in runs for turn in run["turns"]]

    seen: set[str] = set()
    unique: list[tuple[str, str]] = []
    for source, text in found:
        if text and text not in seen:
            seen.add(text)
            unique.append((source, text))
    return unique


async def count_all(texts: list[tuple[str, str]], model: str, api_key: str) -> list[Counted]:
    client = genai.Client(api_key=api_key)
    pace = RateLimiter(rpm=COUNTS_PER_MINUTE)
    counted: list[Counted] = []
    for source, text in texts:
        await pace.wait()
        response = await client.aio.models.count_tokens(model=model, contents=text)
        if response.total_tokens is None:
            raise RuntimeError("Gemini returned no token count")
        counted.append(Counted(source, text, response.total_tokens))
    return counted


def write_fixture(model: str, counted: list[Counted]) -> None:
    content = {
        "model": model,
        "counted_on": date.today().isoformat(),
        "texts": [asdict(entry) for entry in counted],
    }
    FIXTURE.write_text(
        json.dumps(content, ensure_ascii=False, indent=1) + "\n", encoding="utf-8", newline="\n"
    )


def load_fixture() -> tuple[str, list[Counted]]:
    content = json.loads(FIXTURE.read_text(encoding="utf-8"))
    return content["model"], [Counted(**entry) for entry in content["texts"]]


def report(counted: list[Counted]) -> bool:
    """Print estimate against real count per script; False if any estimate is too low."""
    groups: dict[str, list[Counted]] = {}
    for entry in counted:
        groups.setdefault(detect_script(entry.text).script, []).append(entry)
    groups["all"] = counted

    header = ("script", "texts", "real", "estimate", "ratio", "least", "most")
    print("{:12} {:>5} {:>7} {:>8} {:>6} {:>6} {:>6}".format(*header))
    for script, entries in groups.items():
        real = sum(e.tokens for e in entries)
        estimate = sum(estimate_tokens(e.text) for e in entries)
        ratios = [estimate_tokens(e.text) / e.tokens for e in entries]
        print(
            f"{script:12} {len(entries):5} {real:7} {estimate:8} {estimate / real:6.2f} "
            f"{min(ratios):6.2f} {max(ratios):6.2f}"
        )

    too_low = [e for e in counted if estimate_tokens(e.text) < e.tokens]
    for entry in too_low:
        print(
            f"TOO LOW: estimate {estimate_tokens(entry.text)}, real {entry.tokens}: {entry.text!r}"
        )
    return not too_low


def main() -> None:
    use_utf8_console()
    settings = get_settings()
    parser = argparse.ArgumentParser(description="Compare estimate_tokens with Gemini's count.")
    parser.add_argument("--count", action="store_true", help="ask Gemini and rewrite the fixture")
    parser.add_argument("--replies", type=Path, help="results.json of an eval run (with --count)")
    parser.add_argument("--model", default=settings.AGENT_MODEL)
    args = parser.parse_args()

    if args.count:
        if not settings.GEMINI_API_KEY:
            sys.exit("GEMINI_API_KEY is not set in .env")
        texts = collect_texts(args.replies)
        print(f"Counting {len(texts)} texts with {args.model} ...")
        counted = asyncio.run(count_all(texts, args.model, settings.GEMINI_API_KEY))
        write_fixture(args.model, counted)
        model = args.model
    else:
        model, counted = load_fixture()

    print(f"Model: {model}, {len(counted)} texts\n")
    sys.exit(0 if report(counted) else 1)


if __name__ == "__main__":
    main()
