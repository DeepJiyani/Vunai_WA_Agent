"""Write eval results as JSON (for tooling) and Markdown (for people)."""

import json
from collections import Counter, defaultdict
from dataclasses import asdict
from datetime import datetime
from pathlib import Path

from evals.checks import CheckResult
from evals.judge import SCORE_KEYS, JudgeVerdict
from evals.runner import ScenarioRun, TurnResult
from evals.scenarios import Scenario


def write_results(runs: list[ScenarioRun], out_dir: Path, judge_label: str | None = None) -> Path:
    """Write results.json and report.md into ``out_dir``; return the report path."""
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "results.json").write_text(
        json.dumps([_run_to_dict(r) for r in runs], ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    report = out_dir / "report.md"
    report.write_text(render_markdown(runs, judge_label), encoding="utf-8")
    return report


def load_results(out_dir: Path, scenarios: list[Scenario]) -> list[ScenarioRun]:
    """Read runs saved by ``write_results``; scenarios not in ``scenarios`` are dropped."""
    path = out_dir / "results.json"
    if not path.is_file():
        return []
    by_id = {s.id: s for s in scenarios}
    runs: list[ScenarioRun] = []
    for data in json.loads(path.read_text(encoding="utf-8")):
        if data["scenario"] not in by_id:
            continue
        turns = [
            TurnResult(**{**t, "checks": [CheckResult(**c) for c in t["checks"]]})
            for t in data["turns"]
        ]
        verdict = data["verdict"]
        runs.append(
            ScenarioRun(
                scenario=by_id[data["scenario"]],
                provider=data["provider"],
                model=data["model"],
                prompt_version=data["prompt_version"],
                turns=turns,
                verdict=JudgeVerdict(**verdict) if verdict else None,
            )
        )
    return runs


def _run_to_dict(run: ScenarioRun) -> dict:
    return {
        "scenario": run.scenario.id,
        "provider": run.provider,
        "model": run.model,
        "prompt_version": run.prompt_version,
        "turns": [asdict(t) for t in run.turns],
        "verdict": asdict(run.verdict) if run.verdict else None,
    }


def render_markdown(runs: list[ScenarioRun], judge_label: str | None = None) -> str:
    providers = sorted({r.provider for r in runs})
    sections = [
        f"# Prompt eval report: {datetime.now():%Y-%m-%d %H:%M}",
        _summary_table(runs, providers),
        _failures_by_rule(runs, providers),
        _judge_table(runs, providers, judge_label),
        "## Conversations",
        *(_scenario_section(runs, scenario_id, providers) for scenario_id in _scenario_ids(runs)),
        _review_sheet(runs),
    ]
    return "\n\n".join(s for s in sections if s) + "\n"


def _scenario_ids(runs: list[ScenarioRun]) -> list[str]:
    return list(dict.fromkeys(r.scenario.id for r in runs))


def _summary_table(runs: list[ScenarioRun], providers: list[str]) -> str:
    rows = [
        "## Summary",
        "",
        "| Provider | Model | Prompt version | Turns | Checks passed | Errors | Avg latency |",
        "| --- | --- | --- | --- | --- | --- | --- |",
    ]
    for provider in providers:
        mine = [r for r in runs if r.provider == provider]
        turns = [t for r in mine for t in r.turns]
        checks = [c for t in turns for c in t.checks]
        passed = sum(c.passed for c in checks)
        errors = sum(bool(t.error) for t in turns)
        latencies = [t.latency_ms for t in turns if not t.error]
        avg_latency = f"{sum(latencies) / len(latencies) / 1000:.1f}s" if latencies else "-"
        rate = f"{passed}/{len(checks)} ({passed / len(checks):.0%})" if checks else "-"
        rows.append(
            f"| {provider} | {mine[0].model} | `{mine[0].prompt_version}` | {len(turns)} "
            f"| {rate} | {errors} | {avg_latency} |"
        )
    return "\n".join(rows)


def _failures_by_rule(runs: list[ScenarioRun], providers: list[str]) -> str:
    counts: dict[str, Counter[str]] = defaultdict(Counter)
    for run in runs:
        for turn in run.turns:
            for check in turn.failed_checks:
                counts[f"{check.rule} {check.name}"][run.provider] += 1
    if not counts:
        return "## Failures by rule\n\nNo automatic check failed."

    rows = [
        "## Failures by rule",
        "",
        "| Rule | " + " | ".join(providers) + " |",
        "| --- |" + " --- |" * len(providers),
    ]
    for rule in sorted(counts):
        rows.append(f"| {rule} | " + " | ".join(str(counts[rule][p]) for p in providers) + " |")
    return "\n".join(rows)


def _judge_table(runs: list[ScenarioRun], providers: list[str], judge_label: str | None) -> str:
    judged = [r for r in runs if r.verdict and not r.verdict.error]
    if not judged:
        return ""
    judge_provider = (judge_label or "").split("/")[0]
    caveat = (
        " Same provider as the judged runs: treat scores as indicative, native review decides."
        if judge_provider in {r.provider for r in judged}
        else ""
    )
    failures = sum(1 for r in runs if r.verdict and r.verdict.error)
    rows = [
        "## LLM judge (average, 1–5)",
        "",
        f"Judge: `{judge_label}`.{caveat}"
        + (f" {failures} judgement(s) failed." if failures else ""),
        "",
        "| Provider | " + " | ".join(SCORE_KEYS) + " |",
        "| --- |" + " --- |" * len(SCORE_KEYS),
    ]
    for provider in providers:
        verdicts = [r.verdict for r in judged if r.provider == provider and r.verdict]
        if not verdicts:
            continue
        cells = []
        for key in SCORE_KEYS:
            values = [score for v in verdicts if (score := v.scores.get(key)) is not None]
            cells.append(f"{sum(values) / len(values):.1f}" if values else "-")
        rows.append(f"| {provider} | " + " | ".join(cells) + " |")
    return "\n".join(rows)


def _scenario_section(runs: list[ScenarioRun], scenario_id: str, providers: list[str]) -> str:
    by_provider = {r.provider: r for r in runs if r.scenario.id == scenario_id}
    scenario = next(iter(by_provider.values())).scenario
    lines = [f"### {scenario.title} (`{scenario.id}`)"]
    if scenario.tags:
        lines.append(f"Tags: {', '.join(scenario.tags)}")

    for index, turn in enumerate(scenario.turns):
        lines.append("")
        note = f"  _({turn.note})_" if turn.note else ""
        lines.append(f"**{index + 1}. User:** {turn.user}{note}")
        for provider in providers:
            run = by_provider.get(provider)
            if not run or index >= len(run.turns):
                continue
            lines.append(_reply_line(provider, run.turns[index]))

    for provider in providers:
        verdict = by_provider[provider].verdict if provider in by_provider else None
        if verdict and verdict.notes:
            lines.append(f"\n> Judge on {provider}: {verdict.notes}")
    return "\n".join(lines)


def _reply_line(provider: str, turn: TurnResult) -> str:
    if turn.error:
        return f"- **{provider}** ⚠️ error: {turn.error}"
    failed = turn.failed_checks
    mark = "✅" if not failed else "❌"
    reasons = "; ".join(f"{c.rule} {c.detail}".strip() for c in failed)
    reply = turn.reply.replace("\n", " / ")
    suffix = f"  \n  ↳ _{reasons}_" if reasons else ""
    return f"- **{provider}** {mark} {reply}{suffix}"


def _review_sheet(runs: list[ScenarioRun]) -> str:
    rows = [
        "## Native-speaker review sheet",
        "",
        "Score 1–5. *Natural?* = would a native speaker text like this? "
        "*Language?* = right language, script and register on every turn.",
        "",
        "| Scenario | Provider | Natural? | Language? | Notes |",
        "| --- | --- | --- | --- | --- |",
    ]
    for run in sorted(runs, key=lambda r: (r.scenario.id, r.provider)):
        rows.append(f"| {run.scenario.id} | {run.provider} |  |  |  |")
    return "\n".join(rows)
