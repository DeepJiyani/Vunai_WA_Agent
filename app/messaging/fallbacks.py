"""Fixed texts the bot sends when it cannot give a normal reply, or answers a command.

The language is the user's fixed language if one is set, else the script of what
they last wrote: Gujarati script gets Gujarati, Devanagari gets Hindi, anything else
English. The wording avoids gendered verbs, as the persona requires.
"""

from datetime import datetime
from typing import Literal
from zoneinfo import ZoneInfo

from app.bot.language import detect_script
from app.db.repos.users import Language

FallbackKey = Literal[
    "model_failure",
    "daily_limit",
    "text_only",
    "stopped",
    "resumed",
    "delete_confirm",
    "delete_done",
    "step_limit",
    "time_limit",
    "report_heading",
    "report_saved",
    "report_forgot",
    "report_language",
    "report_reminder_set",
    "report_reminder_cancelled",
]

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
    # The answers to the privacy commands (app.messaging.commands).
    "stopped": {
        "en": "Okay, I've stopped. You won't get any more messages from me. "
        "Send START whenever you want to chat again.",
        "gu": "ઠીક છે, હવે અહીંથી કોઈ મેસેજ નહીં આવે. ફરી વાત કરવી હોય ત્યારે START લખીને મોકલજો.",
        "hi": "ठीक है, अब यहाँ से कोई मैसेज नहीं आएगा। फिर से बात करनी हो तो START लिखकर भेजिए।",
    },
    "resumed": {
        "en": "Welcome back! You can message me again.",
        "gu": "ફરી સ્વાગત છે! હવે ફરી મેસેજ કરી શકો છો.",
        "hi": "वापसी पर स्वागत है! अब फिर से मैसेज कर सकते हैं।",
    },
    "delete_confirm": {
        "en": "This will permanently delete everything stored about you here: your messages, "
        "their summaries and everything remembered about you. It can't be undone. "
        "Reply YES within 10 minutes to confirm. Anything else cancels it.",
        "gu": "આનાથી અહીં સાચવેલું તમારું બધું કાયમ માટે ડિલીટ થઈ જશે: તમારા મેસેજ, તેનો સારાંશ અને "
        "તમારા વિશે યાદ રાખેલી બધી વાતો. આ પાછું નહીં લાવી શકાય. પાકું કરવા 10 મિનિટમાં YES લખીને "
        "મોકલો. બીજું કંઈ પણ લખશો તો ડિલીટ નહીં થાય.",
        "hi": "इससे यहाँ सेव किया हुआ आपका सब कुछ हमेशा के लिए डिलीट हो जाएगा: आपके मैसेज, उनका "
        "सारांश और आपके बारे में याद रखी गई सारी बातें। इसे वापस नहीं लाया जा सकता। पक्का करने के "
        "लिए 10 मिनट के अंदर YES लिखकर भेजिए। कुछ और लिखेंगे तो डिलीट नहीं होगा।",
    },
    "delete_done": {
        "en": "Done. Everything stored about you here is being deleted now, "
        "and you won't get any more messages from me.",
        "gu": "થઈ ગયું. અહીં સાચવેલું તમારું બધું હવે ડિલીટ થઈ રહ્યું છે, અને હવે અહીંથી કોઈ મેસેજ નહીં આવે.",
        "hi": "हो गया। यहाँ सेव किया हुआ आपका सब कुछ अब डिलीट हो रहा है, और अब यहाँ से कोई मैसेज नहीं आएगा।",
    },
    # An agent run that had to stop before the model wrote its reply (Phase 3).
    "step_limit": {
        "en": "Sorry, this needed too many steps, so I had to stop here. "
        "Please send it again, one thing at a time.",
        "gu": "માફ કરજો, આમાં ઘણાં બધાં સ્ટેપ થઈ ગયાં, એટલે અહીં અટકવું પડ્યું. "
        "એક વખતે એક જ વાત લખીને ફરી મોકલજો.",
        "hi": "माफ़ कीजिए, इसमें बहुत ज़्यादा स्टेप हो गए, इसलिए यहीं रुकना पड़ा। "
        "एक बार में एक ही बात लिखकर फिर से भेजिए।",
    },
    "time_limit": {
        "en": "Sorry, this took too long, so I had to stop here. Please send it again in a minute.",
        "gu": "માફ કરજો, આમાં ઘણો સમય લાગ્યો, એટલે અહીં અટકવું પડ્યું. થોડી વાર પછી ફરી મોકલજો.",
        "hi": "माफ़ कीजिए, इसमें बहुत समय लग गया, इसलिए यहीं रुकना पड़ा। थोड़ी देर बाद फिर से भेजिए।",
    },
    # What did happen before a run stopped: a heading, then one line per change.
    "report_heading": {
        "en": "This much was done before that:",
        "gu": "તે પહેલાં આટલું થઈ ગયું હતું:",
        "hi": "उससे पहले इतना हो गया था:",
    },
    "report_saved": {
        "en": "Saved: {detail}",
        "gu": "સાચવેલી વાત: {detail}",
        "hi": "सेव की गई बात: {detail}",
    },
    "report_forgot": {
        "en": "Removed: {detail}",
        "gu": "કાઢી નાખેલી વાત: {detail}",
        "hi": "हटाई गई बात: {detail}",
    },
    "report_language": {
        "en": "Replies from now on in: {detail}",
        "gu": "હવેથી જવાબની ભાષા: {detail}",
        "hi": "अब से जवाब की भाषा: {detail}",
    },
    # Phase 4, approved on 10 December 2026. The detail is "<text>, <day and time>".
    "report_reminder_set": {
        "en": "Reminder set: {detail}",
        "gu": "રિમાઇન્ડર સેટ: {detail}",
        "hi": "रिमाइंडर सेट: {detail}",
    },
    "report_reminder_cancelled": {
        "en": "Reminder cancelled: {detail}",
        "gu": "રિમાઇન્ડર રદ: {detail}",
        "hi": "रिमाइंडर रद्द: {detail}",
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
