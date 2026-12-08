"""History building and turn notes (U8)."""

from datetime import UTC, datetime, timedelta

from app.bot import context
from app.db.repos.messages import HistoryMessage, Role
from app.integrations.base import ChatMessage

NOW = datetime(2026, 12, 9, 12, 0, tzinfo=UTC)


def msg(id: int, role: Role, text: str | None, type: str = "text") -> HistoryMessage:
    return HistoryMessage(
        id=id, role=role, type=type, text=text, reply_to_wa_id=None, sent_at=NOW, created_at=NOW
    )


def test_bursts_are_merged_and_the_history_starts_with_the_user() -> None:
    rows = [
        msg(1, "assistant", "An old reply whose question is no longer in view"),
        msg(2, "user", "kem cho"),
        msg(3, "user", "su chale chhe"),
        msg(4, "assistant", "Majama"),
        msg(5, "user", "saras"),
    ]
    assert context.build_history(rows) == [
        ChatMessage("user", "kem cho\nsu chale chhe"),
        ChatMessage("assistant", "Majama"),
        ChatMessage("user", "saras"),
    ]


def test_media_shows_as_a_placeholder_and_reactions_are_left_out() -> None:
    rows = [
        msg(1, "user", None, "image"),
        msg(2, "user", "aa juo", "image"),
        msg(3, "user", "👍", "reaction"),
        msg(4, "user", None, "audio"),
        msg(5, "user", None, "something_new"),
    ]
    assert context.build_history(rows) == [
        ChatMessage("user", "[photo]\n[photo] aa juo\n[voice message]")
    ]


def test_the_messages_being_answered_come_last() -> None:
    # "second" arrived while the reply to "first" was being written.
    rows = [msg(1, "user", "first"), msg(2, "user", "second"), msg(3, "assistant", "Reply one")]
    assert context.build_history(rows, answering={2}) == [
        ChatMessage("user", "first"),
        ChatMessage("assistant", "Reply one"),
        ChatMessage("user", "second"),
    ]


def test_delay_note_only_for_late_answers() -> None:
    assert context.delay_note(NOW, NOW - timedelta(minutes=14), 15) is None
    assert "about 20 minutes ago" in (
        context.delay_note(NOW, NOW - timedelta(minutes=20), 15) or ""
    )
    assert "about 3 hours ago" in (context.delay_note(NOW, NOW - timedelta(hours=3), 15) or "")
    assert "about 2 days ago" in (context.delay_note(NOW, NOW - timedelta(hours=50), 15) or "")


def test_quoted_note_is_cut_to_a_sensible_length() -> None:
    assert context.quoted_note("Kale malishu") == (
        'The user\'s latest message is a reply to this earlier message: "Kale malishu".'
    )
    assert len(context.quoted_note("x" * 5000)) < 400


def test_turn_notes_take_the_script_from_what_was_typed() -> None:
    history = [ChatMessage("user", "[photo]\nતમે કેમ છો? આજે શું કર્યું?")]
    notes = context.turn_notes(history, "તમે કેમ છો? આજે શું કર્યું?", [None, "An extra note."])
    assert "Gujarati script" in notes and notes.endswith("An extra note.")
