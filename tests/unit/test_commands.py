"""Privacy commands: which messages are one, the near-command hint, the hashed marker,
and the fixed texts (U14 to U17)."""

import pytest

from app.messaging import commands, fallbacks
from app.messaging.commands import detect, privacy_hint
from app.messaging.privacy import contact_hash

# --- U14: commands ----------------------------------------------------------------------

EVERY_PHRASE = [
    (command, phrase) for command, phrases in commands.PHRASES.items() for phrase in phrases
]


@pytest.mark.parametrize(("command", "phrase"), EVERY_PHRASE)
def test_every_phrase_is_its_command_in_any_casing_and_with_end_punctuation(
    command: str, phrase: str
) -> None:
    for written in (
        phrase,
        phrase.upper(),
        phrase.title(),
        f"  {phrase}  ",
        f"{phrase}.",
        f"{phrase}!!",
        f"{phrase} ?",
        f"{phrase}।",
        phrase.replace(" ", "   "),
    ):
        assert detect(written) == command, written


def test_the_phrases_are_the_approved_ones() -> None:
    assert commands.PHRASES["stop"] == {
        "stop",
        "stop karo",
        "bandh karo",
        "band karo",
        "બંધ કરો",
        "बंद करो",
    }
    assert commands.PHRASES["start"] == {"start", "sharu karo", "shuru karo", "શરૂ કરો", "शुरू करो"}
    assert commands.PHRASES["delete"] == {
        "delete my data",
        "delete all my data",
        "maro data delete karo",
        "mera data delete karo",
        "મારો ડેટા ડિલીટ કરો",
        "मेरा डेटा डिलीट करो",
    }
    assert commands.PHRASES["yes"] == {"yes", "haa", "ha", "haan", "હા", "हाँ", "हां"}


@pytest.mark.parametrize(
    "text",
    [
        "Can you delete my data from my phone?",
        "please stop",
        "stop it",
        "I can't stop laughing",
        "delete my data please",
        "yes please",
        "yes, do it",
        "haan bhai",
        "start the timer",
        "bus stop kya chhe",
        "",
        "   ",
        "?",
        "બંધ કરો ને",
    ],
)
def test_a_sentence_that_contains_a_phrase_is_not_a_command(text: str) -> None:
    assert detect(text) is None


# --- U15: the near-command hint ------------------------------------------------------------


@pytest.mark.parametrize(
    "text",
    [
        "please delete all my data",
        "મારો ડેટા કાઢી નાખ",
        "mera data hata do",
        "can you erase my chat history?",
        "forget everything, wipe my data",
        "मेरा डेटा हटा दो",
        "please stop messaging me",
        "ab band kar do yaar",
        "how do I unsubscribe",
        "મેસેજ બંધ કરી દો",
    ],
)
def test_a_wish_to_stop_or_delete_that_is_no_command_gets_the_hint(text: str) -> None:
    hint = privacy_hint(text)
    assert hint is not None
    assert "STOP" in hint and "DELETE MY DATA" in hint and "never say" in hint


@pytest.mark.parametrize(
    "text",
    [
        "kem cho",
        "aaje office ma bahu kaam hatu",
        "delete the photo I sent you",  # nothing about their data
        "mari exam ni date kai chhe",
        "what data do you need for the form?",
        "મને એક વાર્તા કહો",
        "stop",  # an exact command is handled by code, not by a hint
        "delete my data",
    ],
)
def test_ordinary_messages_and_exact_commands_get_no_hint(text: str) -> None:
    assert privacy_hint(text) is None


# --- U16: the hashed marker ---------------------------------------------------------------


def test_the_same_number_and_key_give_the_same_hash_and_another_key_another() -> None:
    first = contact_hash("919800000001", "key-one")

    assert first == contact_hash("919800000001", "key-one")
    assert first != contact_hash("919800000001", "key-two")
    assert first != contact_hash("919800000002", "key-one")
    assert len(first) == 64 and "9800000001" not in first  # the number is not in it


def test_a_hash_needs_a_key() -> None:
    with pytest.raises(ValueError, match="DATA_HASH_KEY"):
        contact_hash("919800000001", "")


# --- U17: the four fixed texts ---------------------------------------------------------------


def test_the_command_texts_exist_in_three_languages_and_name_their_keyword() -> None:
    for key in ("stopped", "resumed", "delete_confirm", "delete_done"):
        assert set(fallbacks.TEXTS[key]) == {"en", "gu", "hi"}
    for language in ("en", "gu", "hi"):
        assert "START" in fallbacks.fallback_text("stopped", language)
        confirm = fallbacks.fallback_text("delete_confirm", language)
        assert "YES" in confirm and "10" in confirm
