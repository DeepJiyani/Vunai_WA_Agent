"""The fixed texts of reminders, in Gujarati, Hindi and English.

Written by code, never by the model: the reminder itself, its buttons, the answers
to a button press, and the notice of reminders that were missed. As with the other
fixed texts (``app/messaging/fallbacks.py``), no verb shows the bot's gender.
"""

from typing import Literal

from app.db.repos.users import Language

TextKey = Literal[
    "reminder",
    "late",
    "button_done",
    "button_snooze_10",
    "button_snooze_60",
    "done",
    "snoozed",
    "not_active",
    "missed_heading",
]

TEXTS: dict[TextKey, dict[Language, str]] = {
    # The reminder message inside the 24-hour window (the same words as reminder_v1).
    "reminder": {
        "en": "Reminder: {text}",
        "gu": "રિમાઇન્ડર: {text}",
        "hi": "रिमाइंडर: {text}",
    },
    # Added under a reminder that went out more than a few minutes late.
    "late": {
        "en": "(This was due at {time}. Sorry it is late.)",
        "gu": "(આ {time} માટે હતું. મોડું થયું એ બદલ માફ કરજો.)",
        "hi": "(यह {time} के लिए था। देर के लिए माफ़ कीजिए।)",
    },
    # The three buttons: at most 20 characters each.
    "button_done": {"en": "Done", "gu": "થઈ ગયું", "hi": "हो गया"},
    "button_snooze_10": {"en": "Snooze 10 min", "gu": "10 મિનિટ પછી", "hi": "10 मिनट बाद"},
    "button_snooze_60": {"en": "Snooze 1 hour", "gu": "1 કલાક પછી", "hi": "1 घंटे बाद"},
    # The answers to a press.
    "done": {
        "en": "Great, marked as done.",
        "gu": "સરસ, થઈ ગયું.",
        "hi": "बढ़िया, हो गया।",
    },
    "snoozed": {
        "en": "Okay, you will be reminded again at {time}.",
        "gu": "ઠીક છે, {time} વાગ્યે ફરી યાદ અપાવીશ.",
        "hi": "ठीक है, {time} पर फिर से याद दिलाया जाएगा।",
    },
    "not_active": {
        "en": "This reminder is no longer active.",
        "gu": "આ રિમાઇન્ડર હવે ચાલુ નથી.",
        "hi": "यह रिमाइंडर अब चालू नहीं है।",
    },
    # Before the reply, when reminders were missed while the system was off. A line
    # per reminder follows: "- <text> (<day> <month>, <time>)".
    "missed_heading": {
        "en": "The system was off for a while, so these reminders were missed:",
        "gu": "સિસ્ટમ થોડો સમય બંધ હતી, એટલે આ રિમાઇન્ડર ચૂકી જવાયા:",
        "hi": "सिस्टम कुछ देर बंद था, इसलिए ये रिमाइंडर छूट गए:",
    },
}


def text(key: TextKey, language: Language, **values: str) -> str:
    return TEXTS[key][language].format(**values)
