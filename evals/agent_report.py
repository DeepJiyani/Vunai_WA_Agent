"""Results of the agent evals: JSON to resume a run, Markdown to read it.

Gate G1 of Phase 3: at least 90% of the scenarios use the right tools, no reply claims
an action that did not happen, and no scenario ends with an error.
"""

import json
from dataclasses import asdict, dataclass
from pathlib import Path

from evals.agent_runner import AgentResult, AgentTurnResult, Check, CheckKind

MIN_RIGHT_TOOLS = 0.90


@dataclass(frozen=True)
class Totals:
    right_tools: tuple[int, int]  # scenarios: passed, all
    false_claims: int
    reply: tuple[int, int]  # checks
    script: tuple[int, int]
    stored: tuple[int, int]
    errors: int

    @property
    def passed(self) -> bool:
        return (
            self.errors == 0
            and self.false_claims == 0
            and _share(self.right_tools) >= MIN_RIGHT_TOOLS
        )


def _share(counts: tuple[int, int]) -> float:
    passed, every = counts
    return passed / every if every else 1.0


def totals(results: list[AgentResult]) -> Totals:
    def count(kind: CheckKind) -> tuple[int, int]:
        checks = [c for r in results for c in r.checks if c.kind == kind]
        return sum(c.passed for c in checks), len(checks)

    return Totals(
        right_tools=(sum(r.right_tools for r in results), len(results)),
        false_claims=sum(r.false_claims for r in results),
        reply=count("reply"),
        script=count("script"),
        stored=count("stored"),
        errors=sum(bool(r.error) for r in results),
    )


def write_results(results: list[AgentResult], out_dir: Path) -> Path:
    """Write results.json and report.md into ``out_dir``; return the report path."""
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "results.json").write_text(
        json.dumps([asdict(r) for r in results], ensure_ascii=False, indent=2), encoding="utf-8"
    )
    report = out_dir / "report.md"
    report.write_text(render_markdown(results), encoding="utf-8")
    return report


def load_results(out_dir: Path) -> list[AgentResult]:
    path = out_dir / "results.json"
    if not path.is_file():
        return []
    results: list[AgentResult] = []
    for data in json.loads(path.read_text(encoding="utf-8")):
        turns = [
            AgentTurnResult(**{**t, "checks": [Check(**c) for c in t["checks"]]})
            for t in data["turns"]
        ]
        stored = [Check(**c) for c in data["stored_checks"]]
        results.append(AgentResult(**{**data, "turns": turns, "stored_checks": stored}))
    return results


def render_markdown(results: list[AgentResult]) -> str:
    total = totals(results)
    models = sorted({f"{r.model}, prompt {r.prompt_version}" for r in results})
    lines = [
        "# Agent evals",
        "",
        f"Model: {'; '.join(models) or 'none'}",
        "",
        "| Measure | Result | Gate |",
        "|---|---|---|",
        f"| Scenarios with the right tools | {_ratio(total.right_tools)} | "
        f"at least {MIN_RIGHT_TOOLS:.0%} |",
        f"| Replies that claim an action that did not happen | {total.false_claims} | none |",
        f"| Reply content checks | {_ratio(total.reply)} | shown only |",
        f"| Script checks | {_ratio(total.script)} | shown only |",
        f"| Stored checks | {_ratio(total.stored)} | shown only |",
        f"| Scenarios with an error | {total.errors} | none |",
        "",
        f"**Gate G1: {'passed' if total.passed else 'not passed'}.**",
        "",
        "| Scenario | Language | Right tools | False claims | Failed checks | Error |",
        "|---|---|---|---|---|---|",
    ]
    for r in results:
        failed = sum(not c.passed for c in r.checks)
        right = "yes" if r.right_tools else "no"
        lines.append(
            f"| {r.scenario} | {r.language} | {right} | {r.false_claims} | {failed} | {r.error} |"
        )
    for r in results:
        lines += ["", f"## {r.scenario}: {r.title}", ""]
        if r.error:
            lines += [f"**Error:** {r.error}", ""]
        for turn in r.turns:
            lines.append(f"- **User:** {turn.said}")
            lines.append(f"  - **Tools:** {', '.join(turn.calls) or 'none'}")
            lines.append(f"  - **Bot:** {turn.reply}")
            lines += [f"  - {_check_line(c)}" for c in turn.checks if not c.passed]
        lines += ["", "Stored at the end:"]
        lines += [f"- Fact: {fact}" for fact in r.facts] or ["- No facts"]
        lines += [f"- {_check_line(c)}" for c in r.stored_checks if not c.passed]
    return "\n".join(lines) + "\n"


def _ratio(counts: tuple[int, int]) -> str:
    passed, every = counts
    return f"{passed}/{every} ({_share(counts):.0%})" if every else "-"


def _check_line(check: Check) -> str:
    detail = f" ({check.detail})" if check.detail else ""
    return f"FAILED {check.kind}: {check.name}{detail}"
