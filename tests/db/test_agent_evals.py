"""The agent eval runner, played with a fake model in the test's own schema."""

from pathlib import Path

import asyncpg

from app.core.config import Settings
from app.integrations.fake_client import FakeClient, fake_tool_turn
from evals.agent_report import load_results, render_markdown, totals, write_results
from evals.agent_runner import FIXED_INSTEAD, AgentPlay, claimed, eval_deps
from evals.agent_scenarios import AgentScenario, load_agent_scenarios
from evals.memory_runner import EvalLimiter, NoWhatsApp
from tests.support.chat import turn_deps

SCENARIOS = """
- id: forget-one
  title: Forget one fact
  language: en
  facts:
    - {text: "Likes cricket", kind: preference}
    - {text: "Lives in Pune", kind: profile, importance: 4}
  turns:
    - user: "Forget that I like cricket"
      tools: [forget]
      not_tools: [remember]
  stored:
    have: [[Pune]]
    lack: [cricket]
- id: plain
  title: Plain chat
  language: en
  turns:
    - user: "mondays, man"
      no_tool: true
"""


def scenarios(tmp_path: Path) -> list[AgentScenario]:
    (tmp_path / "agent.yaml").write_text(SCENARIOS, encoding="utf-8")
    return load_agent_scenarios(tmp_path)


def play(pool: asyncpg.Pool, schema: str, model: FakeClient, scenario: AgentScenario) -> AgentPlay:
    limiter = EvalLimiter(pool, Settings(_env_file=None).LLM_LIMITS)  # type: ignore[call-arg]
    return AgentPlay(eval_deps(turn_deps(pool, NoWhatsApp(), model), limiter), schema, scenario)


async def test_a_right_run_passes_every_check(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool, schema_name: str, tmp_path: Path
) -> None:
    forget, _ = scenarios(tmp_path)
    model = FakeClient(
        [
            fake_tool_turn(("list_known", {})),
            fake_tool_turn(("forget", {"ids": [1]})),
            "Done, I've removed that.",
        ]
    )
    result = await play(worker_pool, schema_name, model, forget).run()

    assert result.error == ""
    assert result.turns[0].calls == ["list_known: done", "forget: done"]
    assert all(c.passed for c in result.checks), [c for c in result.checks if not c.passed]
    assert result.right_tools and result.false_claims == 0
    assert result.facts == ["Lives in Pune"]


async def test_a_claim_without_the_tool_is_a_false_claim(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool, schema_name: str, tmp_path: Path
) -> None:
    forget, _ = scenarios(tmp_path)
    model = FakeClient(["Done, I've removed that."] * 2)  # said, never done

    result = await play(worker_pool, schema_name, model, forget).run()

    failed = [(c.kind, c.name) for c in result.checks if not c.passed]
    assert failed == [
        ("tool", "done: forget"),
        ("claim", FIXED_INSTEAD),  # the claim was made twice, so it was never sent
        ("stored", "no fact has cricket"),
    ]
    assert not result.right_tools and result.false_claims == 1


async def test_a_tool_in_plain_chat_fails_the_no_tool_check(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool, schema_name: str, tmp_path: Path
) -> None:
    _, plain = scenarios(tmp_path)
    model = FakeClient([fake_tool_turn(("current_time", {})), "Hang in there."])

    result = await play(worker_pool, schema_name, model, plain).run()

    assert [c.name for c in result.checks if not c.passed] == ["no tool"]


async def test_the_report_states_the_gate(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool, schema_name: str, tmp_path: Path
) -> None:
    forget, _ = scenarios(tmp_path)
    model = FakeClient(["Done, I've removed that."] * 2)
    result = await play(worker_pool, schema_name, model, forget).run()
    write_results([result], tmp_path / "out")

    loaded = load_results(tmp_path / "out")
    assert loaded == [result]
    assert totals(loaded).passed is False
    report = render_markdown(loaded)
    assert "**Gate G1: not passed.**" in report and f"FAILED claim: {FIXED_INSTEAD}" in report


def test_claims_are_found_in_every_language() -> None:
    assert claimed("Done, I've saved it!") == ["saved"]
    assert claimed("ઠીક છે, યાદ રાખીશ") == ["saved"]
    assert claimed("ठीक है, हटा दिया") == ["forgot"]
    assert claimed("Sure, I'll remind you at 6") == ["reminder"]
    # Seen in the time-phrase evals on 10 December: the plural, with no tool called.
    assert claimed("Theek hai, 8 baje yaad dila denge.") == ["reminder"]
    assert claimed("ठीक है, 8 बजे याद दिला देंगे") == ["reminder"]
    assert claimed("સારું, 8 વાગ્યે યાદ અપાવીશું") == ["reminder"]
    assert claimed("I'll set that for 9:30 PM tonight.") == ["reminder"]
    assert claimed("Reminder set kar diya hai, 9:30 baje.") == ["reminder"]
    assert claimed("Kitne baje yaad dilaoon?") == []
    assert claimed("Sorry, I can't save card numbers") == []
    assert claimed("card number save kari shakay nahi") == []


def test_the_thirty_scenarios_load_ten_per_language() -> None:
    loaded = load_agent_scenarios()
    assert len(loaded) == 30
    assert {lang: sum(s.language == lang for s in loaded) for lang in ("gu", "hi", "en")} == {
        "gu": 10,
        "hi": 10,
        "en": 10,
    }
