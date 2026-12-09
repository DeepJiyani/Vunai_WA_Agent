"""Fixed texts: language choice and the reset time (U7)."""

from datetime import UTC, datetime

import pytest

from app.bot.language import detect_script
from app.messaging import fallbacks


@pytest.mark.parametrize(
    ("user_language", "text", "expected"),
    [
        (None, "તમે કેમ છો?", "gu"),
        (None, "आप कैसे हैं?", "hi"),
        (None, "kem cho", "en"),  # romanized: these are only system messages
        (None, "", "en"),
        ("hi", "તમે કેમ છો?", "hi"),  # the user's fixed language wins
    ],
)
def test_language_for(user_language, text: str, expected: str) -> None:
    assert fallbacks.language_for(user_language, text) == expected


def test_every_text_exists_in_its_own_script() -> None:
    scripts = {"en": "latin", "gu": "gujarati", "hi": "devanagari"}
    for texts in fallbacks.TEXTS.values():
        assert set(texts) == set(scripts)
        for language, text in texts.items():
            words = text.replace("{time}", "").replace("{detail}", "")
            words = words.replace("START", "").replace("YES", "")
            assert detect_script(words).script == scripts[language]
            assert len(text) < 300


def test_the_daily_limit_text_shows_the_reset_time_in_the_users_zone() -> None:
    winter = datetime(2026, 12, 9, 8, 0, tzinfo=UTC)  # midnight Pacific standard time
    summer = datetime(2026, 7, 9, 7, 0, tzinfo=UTC)  # midnight Pacific daylight time
    assert fallbacks.clock_time(winter, "Asia/Kolkata") == "1:30 PM"
    assert fallbacks.clock_time(summer, "Asia/Kolkata") == "12:30 PM"
    text = fallbacks.fallback_text("daily_limit", "en", time="1:30 PM")
    assert text.endswith("Please write again after 1:30 PM.")
