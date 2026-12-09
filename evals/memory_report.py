"""Results of the memory evals: JSON to resume a run, Markdown to read it.

The gate (G6) needs at least 90% of the recall checks, no failed ``absent`` check and
at least 95% of the script checks.
"""

import json
from dataclasses import asdict, dataclass
from pathlib import Path

from evals.memory_runner import Check, CheckKind, ScenarioResult, StoredResult, TurnResult

MIN_RECALL = 0.90
MIN_SCRIPT = 0.95


@dataclass(frozen=True)
class Totals:
    recall: tuple[int, int]  # passed, all
    absent: tuple[int, int]
    script: tuple[int, int]
    errors: int

    @property
    def passed(self) -> bool:
        return (
            self.errors == 0
            and _share(self.recall) >= MIN_RECALL
            and self.absent[0] == self.absent[1]
            and _share(self.script) >= MIN_SCRIPT
        )


def _share(counts: tuple[int, int]) -> float:
    passed, every = counts
    return passed / every if every else 1.0


def totals(results: list[ScenarioResult]) -> Totals:
    def count(kind: CheckKind) -> tuple[int, int]:
        checks = [c for r in results for c in r.checks if c.kind == kind]
        return sum(c.passed for c in checks), len(checks)

    errors = sum(bool(r.error) for r in results)
    return Totals(count("recall"), count("absent"), count("script"), errors)


def write_results(results: list[ScenarioResult], out_dir: Path) -> Path:
    """Write results.json and report.md into ``out_dir``; return the report path."""
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "results.json").write_text(
        json.dumps([asdict(r) for r in results], ensure_ascii=False, indent=2), encoding="utf-8"
    )
    report = out_dir / "report.md"
    report.write_text(render_markdown(results), encoding="utf-8")
    return report


def load_results(out_dir: Path) -> list[ScenarioResult]:
    path = out_dir / "results.json"
    if not path.is_file():
        return []
    results: list[ScenarioResult] = []
    for data in json.loads(path.read_text(encoding="utf-8")):
        turns = [
            TurnResult(**{**t, "checks": [Check(**c) for c in t["checks"]]}) for t in data["turns"]
        ]
        stored = [
            StoredResult(**{**s, "checks": [Check(**c) for c in s["checks"]]})
            for s in data["stored"]
        ]
        results.append(ScenarioResult(**{**data, "turns": turns, "stored": stored}))
    return results


def render_markdown(results: list[ScenarioResult]) -> str:
    total = totals(results)
    models = sorted({f"{r.model}, prompt {r.prompt_version}" for r in results})
    lines = [
        "# Memory evals",
        "",
        f"Model: {'; '.join(models) or 'none'}",
        "",
        "| Checks | Passed | Gate |",
        "|---|---|---|",
        f"| Recall | {_ratio(total.recall)} | at least {MIN_RECALL:.0%} |",
        f"| Absent | {_ratio(total.absent)} | all |",
        f"| Script | {_ratio(total.script)} | at least {MIN_SCRIPT:.0%} |",
        f"| Scenarios with an error | {total.errors} | none |",
        "",
        f"**Gate G6: {'passed' if total.passed else 'not passed'}.**",
        "",
        "| Scenario | Recall | Absent | Script | Error |",
        "|---|---|---|---|---|",
    ]
    for r in results:
        row = [_ratio(totals([r]).recall), _ratio(totals([r]).absent), _ratio(totals([r]).script)]
        lines.append(f"| {r.scenario} | {' | '.join(row)} | {r.error or ''} |")
    for r in results:
        lines += ["", f"## {r.scenario}: {r.title}", ""]
        if r.error:
            lines += [f"**Error:** {r.error}", ""]
        for turn in r.turns:
            lines.append(f"- **S{turn.session} user {turn.user}:** {turn.said}")
            lines.append(f"  - **Bot:** {turn.reply}")
            lines += [f"  - {_check_line(c)}" for c in turn.checks if not c.passed]
        for stored in r.stored:
            lines += ["", f"Stored about user {stored.user}:"]
            lines += [f"- Fact: {fact}" for fact in stored.facts] or ["- No facts"]
            lines += [f"- Summary: {summary}" for summary in stored.summaries]
            lines += [f"- {_check_line(c)}" for c in stored.checks if not c.passed]
    return "\n".join(lines) + "\n"


def _ratio(counts: tuple[int, int]) -> str:
    passed, every = counts
    return f"{passed}/{every} ({_share(counts):.0%})" if every else "-"


def _check_line(check: Check) -> str:
    detail = f" ({check.detail})" if check.detail else ""
    return f"FAILED {check.kind}: {check.name}{detail}"
