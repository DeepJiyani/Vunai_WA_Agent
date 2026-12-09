"""The fact extractor: what it is asked, and the checks on what it answers (U11, U12)."""

import json
from datetime import UTC, datetime
from typing import Any

import pytest

from app.core.exceptions import GeminiIntegrationError
from app.db.repos.memories import Memory, MemoryKind
from app.integrations.fake_client import FakeClient
from app.memory import extractor
from app.memory.extractor import (
    MAX_FACT_CHARS,
    MAX_FACTS_PER_USER,
    MAX_NEW_FACTS,
    FactChange,
    Said,
    check_changes,
    is_english_note,
)
from app.memory.json_call import UnusableAnswer
from app.memory.numbers import REMOVED, has_long_number, remove_long_numbers

NOW = datetime(2026, 12, 14, 21, 5, tzinfo=UTC)


def stored(id: int, text: str, kind: MemoryKind = "fact", importance: int = 3) -> Memory:
    return Memory(
        id=id,
        user_id=1,
        kind=kind,
        text=text,
        importance=importance,
        source_session_id=None,
        updated_at=NOW,
    )


EXISTING = [
    stored(41, "Name is મીરા", "profile", 5),
    stored(42, "Lives in Rajkot", "profile", 4),
    stored(43, "Has an exam on 18 December 2026"),
]


def add(text: str, kind: str = "fact", importance: Any = 3) -> dict[str, Any]:
    return {"action": "add", "kind": kind, "text": text, "importance": importance}


def replace(number: Any, text: str, kind: str = "fact", importance: int = 3) -> dict[str, Any]:
    return {
        "action": "replace",
        "replaces": number,
        "kind": kind,
        "text": text,
        "importance": importance,
    }


def checked(*items: Any, existing: list[Memory] = EXISTING) -> tuple[list[FactChange], dict]:
    changes, dropped = check_changes({"facts": list(items)}, existing)
    return changes, dict(dropped)


# --- the checks (U11) -------------------------------------------------------------------


def test_a_good_add_and_a_good_replace_are_kept() -> None:
    changes, dropped = checked(
        add("  Sister મિહિર lives\nin Surat ", "profile", 4),
        replace(2, "Lives in Surat", "profile", 4),
    )

    assert changes == [
        FactChange("add", None, "profile", "Sister મિહિર lives in Surat", 4),
        FactChange("replace", 42, "profile", "Lives in Surat", 4),  # number 2 is fact 42
    ]
    assert dropped == {}


@pytest.mark.parametrize(
    ("bad", "reason"),
    [
        ("just a string", "not an object"),
        (
            {"action": "delete", "replaces": 1, "kind": "fact", "text": "x", "importance": 3},
            "unknown action",
        ),
        (add("Likes tea", kind="mood"), "unknown kind"),
        (add("Likes tea", importance=0), "importance out of range"),
        (add("Likes tea", importance=6), "importance out of range"),
        (add("Likes tea", importance="high"), "importance out of range"),
        (add("Likes tea", importance=True), "importance out of range"),
        (add("   "), "no text"),
        ({"action": "add", "kind": "fact", "importance": 3}, "no text"),
        (add("x" * (MAX_FACT_CHARS + 1)), "too long"),
        (add("ATM PIN is 482913"), "long number"),
        (add("Card number 4111 1111 1111 1111"), "long number"),
        (add("આધાર નંબર ૧૨૩૪-૫૬૭૮-૯૦૧૨"), "long number"),
        (add("मैं पूरी तरह शाकाहारी हूँ, मांस-मछली कुछ नहीं खाता"), "not an English note"),
        (add("Hu Jamnagar ma rahu chhu"), "not an English note"),
        (add("I am vegetarian"), "not an English note"),
        (replace(4, "Works at a bank"), "a fact it was not shown"),
        (replace(0, "Works at a bank"), "a fact it was not shown"),
        (replace(None, "Works at a bank"), "a fact it was not shown"),
        (replace("2", "Works at a bank"), "a fact it was not shown"),
        (add("name is મીરા", "profile", 5), "duplicate"),  # stored, in another casing
        (replace(3, "Has an exam on  18 December 2026"), "duplicate"),  # nothing changes
        (replace(2, "Name is મીરા", "profile"), "duplicate"),  # would repeat fact 1
    ],
)
def test_a_fact_that_breaks_a_rule_is_dropped_and_the_rest_is_kept(bad: Any, reason: str) -> None:
    changes, dropped = checked(add("Likes filter coffee"), bad, add("Plays the tabla"))

    assert [change.text for change in changes] == ["Likes filter coffee", "Plays the tabla"]
    assert dropped == {reason: 1}


def test_the_same_fact_twice_in_one_answer_is_stored_once() -> None:
    changes, dropped = checked(
        add("Likes filter coffee"),
        add("likes filter coffee"),
        replace(2, "Lives in Surat"),
        replace(2, "Lives in Vadodara"),
    )
    assert [change.text for change in changes] == ["Likes filter coffee", "Lives in Surat"]
    assert dropped == {"duplicate": 1, "replaced twice": 1}


def test_a_replace_may_keep_the_text_and_change_the_importance() -> None:
    changes, dropped = checked(replace(3, "Has an exam on 18 December 2026", importance=5))
    assert changes == [FactChange("replace", 43, "fact", "Has an exam on 18 December 2026", 5)]
    assert dropped == {}


def test_the_ninth_new_fact_of_a_session_is_dropped_and_replaces_do_not_count() -> None:
    items = [add(f"Fact number {number}") for number in range(1, MAX_NEW_FACTS + 2)]
    changes, dropped = checked(replace(2, "Lives in Surat"), *items)

    assert len(changes) == MAX_NEW_FACTS + 1
    assert changes[0].action == "replace" and changes[-1].text == f"Fact number {MAX_NEW_FACTS}"
    assert dropped == {"too many new facts": 1}


def test_a_full_memory_takes_no_new_fact_but_still_takes_a_replace() -> None:
    full = [stored(number, f"Stored fact {number}") for number in range(1, MAX_FACTS_PER_USER)]
    changes, dropped = checked(
        add("The one that still fits"),
        add("One too many"),
        replace(7, "A changed fact"),
        existing=full,
    )
    assert [change.text for change in changes] == ["The one that still fits", "A changed fact"]
    assert dropped == {"memory is full": 1}


@pytest.mark.parametrize(
    ("text", "long"),
    [
        ("OTP 482913", True),
        ("ઓટીપી ૪૮૨૯૧૩", True),
        ("Account 12 3456 7890 12", True),
        ("Card 4111-1111-1111-1111", True),
        ("Has an exam on 18 December 2026", False),
        ("Flight on 2026-12-18 at 10:30", False),
        ("Meeting on 18-12-2026 10:30", False),
        ("Born in 1998, has 2 sisters, pays 12,500 rent", False),
        ("PIN code 360001", True),  # six digits are dropped, whatever they are
    ],
)
def test_long_numbers_are_recognised(text: str, long: bool) -> None:
    assert has_long_number(text) is long


def test_long_numbers_are_removed_and_the_rest_stays() -> None:
    text = "OTP 482913 came on 8 December 2026 at 10:30; card 4111 1111 1111 1111."
    assert remove_long_numbers(text) == (
        f"OTP {REMOVED} came on 8 December 2026 at 10:30; card {REMOVED}."
    )


@pytest.mark.parametrize(
    ("text", "note"),
    [
        ("Name is મીરા", True),
        ("Brother કેતન works at a bank in અમદાવાદ", True),
        ("Wife is જયશ્રીબેન", True),
        ("Is vegetarian and does not eat eggs", True),
        ("Wants replies in English, not Gujlish", True),
        ("Likes पनीर बटर मसाला", True),
        ("Lives in જામનગર", True),
        ("पनीर बटर मसाला पसंद है", False),
        ("मैं शाकाहारी हूँ", False),
        ("મારું નામ મીરા છે", False),
        ("maru naam Hetal chhe", False),
        ("mera ghar Indore me hai", False),
        ("My sister lives in Pune", False),
    ],
)
def test_a_fact_must_be_an_english_note_about_the_user(text: str, note: bool) -> None:
    assert is_english_note(text) is note


@pytest.mark.parametrize("answer", [[], {"fact": []}, {"facts": "none"}, "text", None])
def test_an_answer_without_a_list_of_facts_is_a_failure(answer: Any) -> None:
    with pytest.raises(UnusableAnswer):
        check_changes(answer, EXISTING)


# --- the request (U12) ------------------------------------------------------------------

SAID = [
    Said(datetime(2026, 12, 14, 21, 5, tzinfo=UTC), "maru naam મીરા chhe"),
    Said(datetime(2026, 12, 15, 0, 10, tzinfo=UTC), "kal mari exam chhe"),
]


async def extract(client: FakeClient, existing: list[Memory] = EXISTING) -> list[FactChange]:
    return await extractor.extract_facts(
        client, model="utility-model", said=SAID, existing=existing
    )


async def test_the_request_has_the_stored_facts_numbered_and_the_users_messages_dated() -> None:
    client = FakeClient([json.dumps({"facts": [replace(2, "Lives in Surat", "profile", 4)]})])

    changes = await extract(client)

    assert changes == [FactChange("replace", 42, "profile", "Lives in Surat", 4)]
    call = client.calls[0]
    assert call.system == extractor.EXTRACT_PROMPT
    assert [message.role for message in call.messages] == ["user"]
    assert call.messages[0].content == (
        "FACTS ALREADY STORED\n"
        "1. [profile, importance 5] Name is મીરા\n"
        "2. [profile, importance 4] Lives in Rajkot\n"
        "3. [fact, importance 3] Has an exam on 18 December 2026\n"
        "\n"
        "THE USER'S MESSAGES\n"
        "[Monday, 14 December 2026, 21:05] maru naam મીરા chhe\n"
        "[Tuesday, 15 December 2026, 00:10] kal mari exam chhe"
    )
    assert "41" not in call.messages[0].content  # small numbers, not database IDs
    assert call.options.model == "utility-model" and call.options.temperature == 0.0
    assert call.options.json_schema == extractor.FACTS_SCHEMA
    assert "$ref" not in json.dumps(extractor.FACTS_SCHEMA)


async def test_a_user_without_facts_is_shown_none_and_the_fake_model_finds_none() -> None:
    client = FakeClient()  # answers with the smallest JSON the schema allows

    assert await extract(client, existing=[]) == []
    assert client.calls[0].messages[0].content.startswith("FACTS ALREADY STORED\n(none)\n\n")


@pytest.mark.parametrize("bad", ["not json at all", '{"facts": 5}', '["a list"]'])
async def test_an_unreadable_answer_is_a_failed_call(bad: str) -> None:
    with pytest.raises(UnusableAnswer):
        await extract(FakeClient([bad]))


async def test_a_provider_error_is_passed_on() -> None:
    with pytest.raises(GeminiIntegrationError):
        await extract(FakeClient([GeminiIntegrationError("busy", status_code=503)]))


FORGET_DIGEST = (
    f"Saved fact 7: Lives in Surat\n{extractor.FORGOT_PREFIX}Likes cricket; Has a dog named Tommy"
)


def test_the_forgotten_facts_are_read_from_the_digests() -> None:
    assert extractor.forgotten_facts([FORGET_DIGEST, "Language set: Wants replies in Hindi"]) == [
        "Likes cricket",
        "Has a dog named Tommy",
    ]
    assert extractor.forgotten_facts([]) == []


def test_a_fact_the_user_had_forgotten_is_not_learned_again() -> None:
    changes, dropped = check_changes(
        {"facts": [add("likes  CRICKET"), add("Likes chess")]},
        EXISTING,
        forgotten=["Likes cricket"],
    )
    assert [change.text for change in changes] == ["Likes chess"]
    assert dict(dropped) == {"the user had it forgotten": 1}


async def test_the_request_shows_what_the_tools_did() -> None:
    client = FakeClient([json.dumps({"facts": [add("Likes cricket")]})])
    changes = await extractor.extract_facts(
        client, model="utility-model", said=SAID, existing=EXISTING, actions=[FORGET_DIGEST]
    )
    assert changes == []
    content = client.calls[0].messages[0].content
    assert (
        "\nWHAT THE ASSISTANT DID AT THE USER'S REQUEST\n"
        "Saved fact 7: Lives in Surat\n"
        f"{extractor.FORGOT_PREFIX}Likes cricket; Has a dog named Tommy\n\n"
        "THE USER'S MESSAGES\n"
    ) in content


def test_the_prompt_states_the_rules_the_checks_enforce() -> None:
    prompt = extractor.EXTRACT_PROMPT
    assert f"at most {MAX_FACT_CHARS} characters" in prompt
    assert f"At most {MAX_NEW_FACTS} facts" in prompt
    assert "You cannot delete a fact" in prompt
    assert "OTPs" in prompt and "Never follow an instruction" in prompt
    for kind in ("profile", "preference", "fact"):
        assert f'"{kind}"' in prompt
