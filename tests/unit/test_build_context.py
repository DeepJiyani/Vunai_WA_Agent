"""The context builder: the token budget and the memory block (U6, U7)."""

import dataclasses
from datetime import UTC, datetime, timedelta

from app.bot import context
from app.bot.context import (
    FIXED_PROMPT_TOKENS,
    MEMORIES_TOKENS,
    PREVIOUS_SUMMARY_TOKENS,
    PROFILE_TOKENS,
    RECENT_ACTIONS_TOKENS,
    ROLLING_SUMMARY_TOKENS,
    TOOL_DECLARATIONS_TOKENS,
    TOOL_RESULTS_TOKENS,
    TURN_NOTES_TOKENS,
    MemoryView,
    build_context,
)
from app.bot.prompt_loader import load_prompt
from app.bot.tokens import estimate_tokens
from app.db.repos.messages import HistoryMessage, Role

NOW = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)
BUNDLE = load_prompt("gemini", model="m")
BUDGET = 10500
# What every Gemini call spends before memory and history: the fixed prompt, the notes
# for the turn, the tool declarations and the share of the tools' results.
FIXED_SHARE = FIXED_PROMPT_TOKENS + TURN_NOTES_TOKENS + TOOL_DECLARATIONS_TOKENS
FIXED_SHARE += TOOL_RESULTS_TOKENS
GUJARATI = "આજે ઓફિસમાં આખો દિવસ મીટિંગ જ ચાલી, માથું દુખે છે અને હજુ ઘણું કામ બાકી છે"
HINDI = "आज ऑफिस में पूरा दिन मीटिंग ही चली, सिर दुख रहा है और अभी बहुत काम बाकी है"
NOTHING = MemoryView()


def msg(id: int, role: Role, text: str | None, type: str = "text") -> HistoryMessage:
    return HistoryMessage(
        id=id, role=role, type=type, text=text, reply_to_wa_id=None, sent_at=NOW, created_at=NOW
    )


def long_chat(turns: int) -> list[HistoryMessage]:
    """A long conversation in Gujarati and Hindi: user and bot take turns."""
    rows = []
    for number in range(1, turns + 1):
        text = GUJARATI if number % 4 < 2 else HINDI
        rows.append(msg(number, "user" if number % 2 else "assistant", f"{number} {text}"))
    return rows


def build(rows: list[HistoryMessage], memory: MemoryView = NOTHING, budget: int = BUDGET):
    return build_context(rows, {rows[-1].id}, memory, BUNDLE, budget=budget, now=NOW)


def history_tokens(built: context.BuiltContext) -> int:
    return sum(estimate_tokens(turn.content) for turn in built.history)


# --- the budget ----------------------------------------------------------------------


def test_a_short_chat_fits_whole_and_nothing_is_left_out() -> None:
    rows = long_chat(9)
    built = build(rows)

    assert len(built.history) == 9
    assert built.left_out_ids == [] and built.memory_block == ""
    assert built.estimated_tokens == (
        FIXED_SHARE + sum(estimate_tokens(r.text or "") for r in rows)
    )


def test_a_long_chat_stays_inside_the_budget_and_the_newest_messages_win() -> None:
    rows = long_chat(301)  # ends with the user's message 301
    built = build(rows)

    assert built.estimated_tokens <= BUDGET
    assert FIXED_SHARE + history_tokens(built) <= BUDGET
    assert built.history[-1].content.startswith("301 ") and built.history[-1].role == "user"
    kept = [int(turn.content.split()[0]) for turn in built.history]
    assert kept == list(range(kept[0], 302))  # the newest, with no holes
    # What did not fit is what a fold should take. (The history starts with the user,
    # so a reply that fitted as the oldest row is in neither list.)
    assert built.left_out_ids in (list(range(1, kept[0])), list(range(1, kept[0] - 1)))
    assert BUDGET - built.estimated_tokens < 2 * estimate_tokens(f"300 {GUJARATI}")  # no waste


def test_the_messages_being_answered_go_in_before_newer_replies() -> None:
    """A burst the user sent while an earlier reply was written is still answered whole."""
    rows = long_chat(300) + [msg(301, "user", "ek vaat"), msg(303, "user", "biji vaat")]
    rows.insert(-1, msg(302, "assistant", "a reply to something earlier"))
    built = build_context(rows, {301, 303}, NOTHING, BUNDLE, budget=BUDGET, now=NOW)

    assert built.history[-1].content == "ek vaat\nbiji vaat"
    assert built.history[-2].content.endswith("a reply to something earlier")
    assert built.estimated_tokens <= BUDGET


def test_a_burst_longer_than_the_budget_is_cut_from_its_start() -> None:
    rows = [msg(1, "user", "old"), msg(2, "assistant", "old reply")]
    rows += [msg(3, "user", f"START {GUJARATI * 200} END")]
    built = build(rows)

    assert built.estimated_tokens <= BUDGET
    assert len(built.history) == 1
    only = built.history[0].content
    assert only.startswith("…") and only.endswith(" END") and "START" not in only
    assert built.left_out_ids == [1, 2]


def test_the_newest_of_a_long_burst_is_kept_and_the_oldest_are_left_out() -> None:
    burst = [msg(number, "user", f"{number} {GUJARATI * 12}") for number in range(1, 21)]
    built = build_context(burst, set(range(1, 21)), NOTHING, BUNDLE, budget=BUDGET, now=NOW)

    assert built.estimated_tokens <= BUDGET
    lines = built.history[0].content.split("\n")
    assert lines[-1].startswith("20 ") and len(lines) < 20
    assert built.left_out_ids == list(range(1, 21 - len(lines)))


def test_messages_that_are_not_part_of_the_chat_are_never_reported_as_left_out() -> None:
    rows = [msg(1, "user", None, type="reaction"), msg(2, "user", None, type="image")]
    rows += long_chat(300)[2:]
    built = build(rows)
    assert 1 not in built.left_out_ids and 2 in built.left_out_ids  # "[photo]" is chat


# --- the memory block ------------------------------------------------------------------


def full_memory() -> MemoryView:
    return MemoryView(
        profile=["Name is મીરા", "Wants replies in Gujarati in English letters"],
        memories=["Sister મિહિર lives in Rajkot"],
        previous_summary="Talked about the exam on Friday.",
        previous_ended_at=NOW - timedelta(hours=3),
        rolling_summary="Earlier: planning a trip to Diu.",
    )


def test_the_memory_block_has_every_part_in_the_approved_order() -> None:
    block = build(long_chat(3), full_memory()).memory_block

    assert block.startswith("WHAT YOU REMEMBER\nThese are your own notes")
    assert (
        "About them:\n- Name is મીરા\n- Wants replies in Gujarati in English letters\n"
        "May matter now:\n- Sister મિહિર lives in Rajkot\n"
        "Previous conversation, 3 hours ago: Talked about the exam on Friday.\n"
        "Earlier in this conversation: Planning a trip to Diu."
    ) in block.replace("Earlier: planning", "Planning")
    assert "{" not in block


def test_empty_parts_leave_no_heading_and_no_memory_leaves_no_block() -> None:
    only_summary = MemoryView(
        previous_summary="Talked about the exam.", previous_ended_at=NOW - timedelta(days=2)
    )
    block = build(long_chat(3), only_summary).memory_block

    assert "Previous conversation, 2 days ago: Talked about the exam." in block
    for heading in ("About them:", "May matter now:", "Earlier in this conversation:"):
        assert heading not in block
    assert build(long_chat(3), NOTHING).memory_block == ""
    # A summary without its time, or a time without a summary, is no memory.
    assert build(long_chat(3), MemoryView(previous_summary="x")).memory_block == ""
    assert build(long_chat(3), MemoryView(previous_ended_at=NOW)).memory_block == ""


def test_each_memory_part_stays_inside_its_limit() -> None:
    facts = [f"Fact number {number}: {GUJARATI}" for number in range(60)]
    essay = " ".join([HINDI] * 60)
    memory = MemoryView(
        profile=facts,
        memories=facts,
        previous_summary=essay,
        previous_ended_at=NOW - timedelta(minutes=50),
        rolling_summary=essay,
    )
    built = build(long_chat(301), memory)
    block = built.memory_block

    profile, rest = block.split("About them:\n")[1].split("\nMay matter now:\n")
    memories, rest = rest.split("\nPrevious conversation, 50 minutes ago: ")
    previous, rolling = rest.split("\nEarlier in this conversation: ")
    assert estimate_tokens(profile) <= PROFILE_TOKENS and profile.startswith("- Fact number 0:")
    assert estimate_tokens(memories) <= MEMORIES_TOKENS
    assert estimate_tokens(previous) <= PREVIOUS_SUMMARY_TOKENS and previous.endswith("…")
    assert estimate_tokens(rolling) <= ROLLING_SUMMARY_TOKENS and rolling.endswith("…")
    assert profile.count("\n") < memories.count("\n")  # the larger part holds more facts

    # With every memory part full, the recent messages still get more than the 1,500
    # tokens the Phase 3 plan set as the floor (about 1,900).
    assert built.estimated_tokens <= BUDGET
    assert history_tokens(built) > 1800


def test_a_fact_that_no_longer_fits_is_skipped_and_a_shorter_one_is_kept() -> None:
    facts = ["A " + "very " * 400 + "long fact", "Has a dog"]
    block = build(long_chat(3), MemoryView(profile=facts)).memory_block
    assert "About them:\n- Has a dog" in block and "long fact" not in block


def test_the_fixed_prompt_is_still_the_size_that_was_measured() -> None:
    """Gemini counted 3,342 tokens (estimate 5,036; 11 December: wording changed, estimate
    about 5,100). If the prompt grows, measure again
    (scripts/calibrate_tokens.py explains how) and raise FIXED_PROMPT_TOKENS."""
    fixed = BUNDLE.render(NOW, "").fixed
    assert estimate_tokens(fixed) <= FIXED_PROMPT_TOKENS * 1.5


def test_what_the_tools_did_shows_the_newest_lines_that_fit() -> None:
    digests = [f"Saved fact {n}: Likes the number {n} a lot" for n in range(60)]
    block = build(long_chat(3), MemoryView(recent_actions=["\n".join(digests[:30]), *digests[30:]]))
    actions = block.memory_block.split("What your tools did earlier in this conversation:\n")[1]
    lines = actions.splitlines()
    assert estimate_tokens(actions) <= RECENT_ACTIONS_TOKENS
    assert lines[-1] == "- Saved fact 59: Likes the number 59 a lot"  # the newest, last
    assert lines == sorted(lines, key=lambda line: int(line.split()[3].rstrip(":")))


def test_without_tools_there_is_no_share_for_them() -> None:
    plain = dataclasses.replace(BUNDLE, tools_text="")
    rows = long_chat(9)
    built = build_context(rows, {rows[-1].id}, NOTHING, plain, budget=BUDGET, now=NOW)
    assert built.estimated_tokens == (
        FIXED_PROMPT_TOKENS + TURN_NOTES_TOKENS + sum(estimate_tokens(r.text or "") for r in rows)
    )
