"""U4 and U5: reminder button IDs, the reminder message and the fixed texts."""

from datetime import UTC, datetime

import pytest

from app.bot.language import detect_script
from app.db.repos.messages import Inbound
from app.db.repos.reminders import Occurrence, Reminder
from app.messaging.content import MAX_BUTTON_TITLE
from app.reminders.schedule import Repeat
from app.reminders.texts import TEXTS
from app.worker.reminder_turn import Press, press_of, reminder_message

NOW = datetime(2026, 12, 11, 2, 30, tzinfo=UTC)


def inbound(type: str, payload: dict | None) -> Inbound:  # type: ignore[type-arg]
    return Inbound(1, "wamid.1", type, "Done", None, NOW, payload)


@pytest.mark.parametrize(
    ("message", "press"),
    [
        (inbound("interactive", {"reply_id": "rem:12:done"}), Press(12, "done")),
        (inbound("interactive", {"reply_id": "rem:7:s10"}), Press(7, "s10")),
        (inbound("button", {"payload": "rem:7:s60"}), Press(7, "s60")),
        (inbound("interactive", {"reply_id": "rem:7:s99"}), None),
        (inbound("interactive", {"reply_id": "chk:7:yes"}), Press(7, "yes")),
        (inbound("button", {"payload": "chk:8:no"}), Press(8, "no")),
        (inbound("button", {"payload": "chk:8:maybe"}), None),
        (inbound("interactive", {"reply_id": "rem:x:done"}), None),
        (inbound("text", {"reply_id": "rem:7:done"}), None),
        (inbound("interactive", None), None),
    ],
)
def test_a_press_is_read_from_its_button_id(message: Inbound, press: Press | None) -> None:
    assert press_of(message) == press


def test_every_text_exists_in_its_own_script() -> None:
    scripts = {"en": "latin", "gu": "gujarati", "hi": "devanagari"}
    for key, texts in TEXTS.items():
        assert set(texts) == set(scripts), key
        for language, words in texts.items():
            plain = words.replace("{text}", "").replace("{time}", "")
            assert detect_script(plain).script == scripts[language], (key, language)


def test_button_titles_fit() -> None:
    for key in ("button_done", "button_snooze_10", "button_snooze_60"):
        for title in TEXTS[key].values():  # type: ignore[index]
            assert 1 <= len(title) <= MAX_BUTTON_TITLE


def make(outcome: str = "due") -> tuple[Reminder, Occurrence]:
    reminder = Reminder(
        id=3, user_id=1, text="Call\nthe doctor", timezone="Asia/Kolkata",
        first_local=datetime(2026, 12, 11, 8, 0), repeat=Repeat(), next_at=None,
        status="finished", ask_until=None, stopped_at=None, stop_reason=None,
        stop_told_at=None, created_at=NOW,
    )  # fmt: skip
    occurrence = Occurrence(9, 3, 1, NOW, outcome, False, NOW, None)  # type: ignore[arg-type]
    return reminder, occurrence


def test_a_due_reminder_has_three_buttons_and_its_template() -> None:
    body, content = reminder_message(*make(), "gu")
    assert body == "રિમાઇન્ડર: Call\nthe doctor"
    assert [b.id for b in content.buttons] == ["rem:9:done", "rem:9:s10", "rem:9:s60"]
    assert [b.title for b in content.buttons] == ["થઈ ગયું", "10 મિનિટ પછી", "1 કલાક પછી"]
    assert content.template is not None
    assert (content.template.name, content.template.language) == ("reminder_v1", "gu")
    assert content.template.params == ("Call the doctor",)  # one line for Meta


def test_a_late_reminder_says_when_it_was_due() -> None:
    body, _ = reminder_message(*make("late"), "en")
    assert body == "Reminder: Call\nthe doctor\n\n(This was due at 8:00 AM. Sorry it is late.)"
