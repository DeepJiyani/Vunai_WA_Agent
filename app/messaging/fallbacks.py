"""Fixed texts the bot sends when it cannot give a normal reply.

The language is the user's fixed language if one is set, else the script of what
they last wrote: Gujarati script gets Gujarati, Devanagari gets Hindi, anything else
English. The wording avoids gendered verbs, as the persona requires.
"""

from datetime import datetime
from typing import Literal
from zoneinfo import ZoneInfo

from app.bot.language import detect_script
from app.db.repos.users import Language

FallbackKey = Literal["model_failure", "daily_limit", "text_only"]

TEXTS: dict[FallbackKey, dict[Language, str]] = {
    "model_failure": {
        "en": "Sorry, I couldn't reply just now. Please send your message again in a minute.",
        "gu": "માફ કરજો, અત્યારે જવાબ આપી શકાયો નહીં. થોડી વાર પછી ફરી મેસેજ મોકલજો.",
        "hi": "माफ़ कीजिए, अभी जवाब नहीं दिया जा सका। थोड़ी देर बाद फिर से मैसेज भेजिए।",
    },
    "daily_limit": {
        "en": "I've reached today's limit and can't reply right now. "
        "Please write again after {time}.",
        "gu": "આજની લિમિટ પૂરી થઈ ગઈ છે, એટલે અત્યારે જવાબ નહીં આપી શકાય. {time} પછી ફરી લખજો.",
        "hi": "आज की लिमिट पूरी हो गई है, इसलिए अभी जवाब नहीं दिया जा सकता। {time} के बाद फिर से लिखिए।",
    },
    "text_only": {
        "en": "For now I can only read text messages. Please type what you'd like to say.",
        "gu": "હાલ ફક્ત લખેલા મેસેજ જ વાંચી શકાય છે. જે કહેવું હોય તે લખીને મોકલજો.",
        "hi": "अभी सिर्फ़ लिखे हुए मैसेज ही पढ़े जा सकते हैं। जो कहना है, लिखकर भेजिए।",
    },
}


def language_for(user_language: Language | None, latest_text: str) -> Language:
    if user_language:
        return user_language
    script = detect_script(latest_text).script
    if script == "gujarati":
        return "gu"
    return "hi" if script == "devanagari" else "en"


def fallback_text(key: FallbackKey, language: Language, **values: str) -> str:
    return TEXTS[key][language].format(**values)


def clock_time(moment: datetime, timezone: str) -> str:
    """A time of day in the user's time zone, e.g. '1:30 PM'."""
    local = moment.astimezone(ZoneInfo(timezone))
    return f"{local.strftime('%I').lstrip('0')}:{local:%M %p}"
