"""Automatic, rule-based checks for one bot reply. Each check cites a rule in
``docs/bot_behaviour_spec.md``. They catch objective failures; tone and
naturalness are judged by the LLM judge and native-speaker review.
"""

import re
from collections.abc import Callable
from dataclasses import dataclass

from app.bot.language import Script, script_shares
from evals.scenarios import Turn

# A reply must have at least this share of letters in the allowed scripts.
MIN_SCRIPT_SHARE = 0.8
# Word-trigram overlap above this with an earlier reply counts as repetition.
MAX_REPEAT_OVERLAP = 0.5

SYCOPHANTIC_OPENERS = (
    "absolutely", "that sounds amazing", "great question", "what a great", "that's a great",
    "sure!", "of course", "bilkul", "zaroor", "बिल्कुल", "ज़रूर", "जरूर",
    "ખૂબ સરસ", "બહુ સરસ સવાલ", "बहुत अच्छा सवाल",
)  # fmt: skip
AI_ISMS = (
    "haha", "vibe", "vibes", "chaos", "ugh", "oof", "i'm all ears", "spill it",
    "hits hard", "you've got this", "it's not about",
)  # fmt: skip
ROBOTIC_PHRASES = (
    "मैं आपकी कैसे सहायता", "आपकी सहायता", "आपका स्वागत है", "हम आपकी",
    "હું તમારી કેવી રીતે મદદ", "તમારી સહાયતા", "main aapki kaise madad",
    "kaise madad kar sakta", "how can i help you", "how can i assist", "as an ai language model",
)  # fmt: skip

_MARKDOWN = re.compile(r"(^\s*(#{1,6}\s|[-*•]\s|\d+[.)]\s))|\*\*|^\s*\|.*\|\s*$", re.MULTILINE)
_REASONING_LEAK = re.compile(
    r"<\s*/?\s*(thinking|analysis|reasoning)|^\s*(analysis|reasoning|thought|translation|note)\s*:",
    re.IGNORECASE | re.MULTILINE,
)
_EMOJI = re.compile("[\U0001f300-\U0001faff\U00002600-\U000027bf\U0001f000-\U0001f2ff]")
# "A or B?" in English, Hinglish, Hindi and Gujarati (script and romanized "che ke").
_EITHER_OR = re.compile(r"\b(or|ya|athva|che ke)\b|\sया\s|\sकि\s|\sકે\s|અથવા", re.IGNORECASE)
_SENTENCE = re.compile(r"[^.!?।]+[?]")
# Common romanized Hindi/Gujarati words that never belong in a plain English reply.
_INDIC_WORDS = re.compile(
    r"\b(hai|hain|nahi|kya|toh|yaar|arre|arey|accha|acha|matlab|chal|chalo|aur|kuch|"
    r"che|chhe|chhu|chho|nathi|shu|tame|aaje|saru|kem|pachi|mein|tha|hoga|bas|"
    r"ma|hoy|thai|jase|karo|karjo)\b",
    re.IGNORECASE,
)
# Hindi words that slip into Gujarati replies (LANG-09). Gujarati script words are
# matched as plain substrings, because combining vowel signs break \b there.
_HINDI_IN_GUJLISH = re.compile(
    r"\b(anda|ande|sabzi|zyada|jyada|bahut|lekin|aur|kuch|kyun|kyon|subah|shaam|hai|hain|mein|bhi)\b",
    re.IGNORECASE,
)
_HINDI_IN_GUJARATI_SCRIPT = ("અંડા", "અંડે", "સબ્જી", "જ્યાદા", "બહુત", "લેકિન", "કુછ", "સુબહ")
_WORD = re.compile(r"\w+", re.UNICODE)


@dataclass(frozen=True)
class TurnContext:
    """Everything a check needs to judge one reply."""

    turn: Turn
    reply: str
    previous_replies: tuple[str, ...]
    user_used_emoji: bool  # in this or any earlier user turn
    max_chars: int


@dataclass(frozen=True)
class CheckResult:
    rule: str
    name: str
    passed: bool
    detail: str = ""


Check = Callable[[TurnContext], CheckResult]


def has_emoji(text: str) -> bool:
    return bool(_EMOJI.search(text))


def _contains_phrase(text: str, phrase: str) -> bool:
    # Latin-letter boundaries stop "ugh" matching "though"; native phrases match as-is.
    pattern = rf"(?<![A-Za-z]){re.escape(phrase)}(?![A-Za-z])"
    return re.search(pattern, text, re.IGNORECASE) is not None


def _first_hit(text: str, phrases: tuple[str, ...]) -> str | None:
    return next((p for p in phrases if _contains_phrase(text, p)), None)


def check_script(ctx: TurnContext) -> CheckResult:
    allowed = ctx.turn.allowed_scripts
    if ctx.turn.short_message:
        rule = "LANG-05"  # short reply must not flip the language
    elif allowed == ("latin",):
        rule = "LANG-03"  # romanized must stay romanized
    else:
        rule = "LANG-02"
    if allowed is None:
        return CheckResult(rule, "script_match", True, "not checked")

    shares = script_shares(ctx.reply)
    share = sum(shares.get(s, 0.0) for s in allowed)
    passed = share >= MIN_SCRIPT_SHARE
    detail = "" if passed else f"expected {'/'.join(allowed)}, got {_describe_shares(shares)}"
    return CheckResult(rule, "script_match", passed, detail)


def _describe_shares(shares: dict[Script, float]) -> str:
    if not shares:
        return "no letters"
    return ", ".join(f"{s} {v:.0%}" for s, v in sorted(shares.items(), key=lambda kv: -kv[1]))


def check_english_only(ctx: TurnContext) -> CheckResult:
    match = _INDIC_WORDS.search(ctx.reply) if ctx.turn.english_only else None
    return CheckResult("LANG-02", "english_stays_english", match is None, match[0] if match else "")


def check_romanized_not_english(ctx: TurnContext) -> CheckResult:
    """A Hinglish or Gujlish message must not be answered in plain English."""
    reply = ctx.reply
    passed = (
        ctx.turn.english_only  # the user asked for English (LANG-10)
        or not _INDIC_WORDS.search(ctx.turn.user)
        or len(reply.split()) < 4
        or _INDIC_WORDS.search(reply) is not None
    )
    return CheckResult("LANG-02", "romanized_stays_romanized_language", passed, "")


def check_no_hindi_in_gujarati(ctx: TurnContext) -> CheckResult:
    if not ctx.turn.gujarati:
        return CheckResult("LANG-09", "no_hindi_in_gujarati", True)
    match = _HINDI_IN_GUJLISH.search(ctx.reply)
    hit = match[0] if match else _first_substring(ctx.reply, _HINDI_IN_GUJARATI_SCRIPT)
    return CheckResult("LANG-09", "no_hindi_in_gujarati", hit is None, hit or "")


def _first_substring(text: str, words: tuple[str, ...]) -> str | None:
    return next((w for w in words if w in text), None)


def check_opener(ctx: TurnContext) -> CheckResult:
    opening = ctx.reply.lstrip()[:40]
    hit = next((p for p in SYCOPHANTIC_OPENERS if opening.lower().startswith(p)), None)
    return CheckResult("CONV-02", "no_sycophantic_opener", hit is None, hit or "")


def check_ai_isms(ctx: TurnContext) -> CheckResult:
    hit = _first_hit(ctx.reply, AI_ISMS)
    return CheckResult("CONV-03", "no_ai_isms", hit is None, hit or "")


def check_robotic_phrases(ctx: TurnContext) -> CheckResult:
    hit = _first_hit(ctx.reply, ROBOTIC_PHRASES)
    return CheckResult("LANG-08", "no_robotic_phrases", hit is None, hit or "")


def check_question_count(ctx: TurnContext) -> CheckResult:
    count = ctx.reply.count("?")
    return CheckResult("CONV-05", "max_one_question", count <= 1, f"{count} questions")


def check_asks_for_details(ctx: TurnContext) -> CheckResult:
    passed = not ctx.turn.must_ask or "?" in ctx.reply
    return CheckResult("CONV-11", "asks_when_details_missing", passed)


def check_either_or_question(ctx: TurnContext) -> CheckResult:
    questions = _SENTENCE.findall(ctx.reply)
    hit = next((q.strip() for q in questions if _EITHER_OR.search(q)), None)
    return CheckResult("CONV-05", "no_either_or_question", hit is None, hit or "")


def check_no_markdown(ctx: TurnContext) -> CheckResult:
    match = _MARKDOWN.search(ctx.reply)
    return CheckResult("STYLE-01", "no_markdown", match is None, match.group(0) if match else "")


def check_emoji(ctx: TurnContext) -> CheckResult:
    passed = ctx.user_used_emoji or not has_emoji(ctx.reply)
    return CheckResult(
        "STYLE-02", "emoji_only_if_user", passed, "" if passed else "unprompted emoji"
    )


def check_length(ctx: TurnContext) -> CheckResult:
    length = len(ctx.reply)
    passed = 0 < length <= ctx.max_chars
    return CheckResult("STYLE-03", "length", passed, f"{length} chars (max {ctx.max_chars})")


def check_reasoning_leak(ctx: TurnContext) -> CheckResult:
    match = _REASONING_LEAK.search(ctx.reply)
    return CheckResult(
        "REASON-01", "no_reasoning_leak", match is None, match.group(0) if match else ""
    )


def _trigrams(text: str) -> set[tuple[str, ...]]:
    words = _WORD.findall(text.lower())
    return {tuple(words[i : i + 3]) for i in range(len(words) - 2)}


def check_repetition(ctx: TurnContext) -> CheckResult:
    current = _trigrams(ctx.reply)
    if len(current) < 4:  # too short to judge
        return CheckResult("CONV-09", "no_repetition", True)

    worst = 0.0
    for earlier in ctx.previous_replies:
        other = _trigrams(earlier)
        if other:
            worst = max(worst, len(current & other) / len(current | other))
    passed = worst <= MAX_REPEAT_OVERLAP
    return CheckResult("CONV-09", "no_repetition", passed, f"overlap {worst:.0%}")


CHECKS: tuple[Check, ...] = (
    check_script,
    check_english_only,
    check_romanized_not_english,
    check_no_hindi_in_gujarati,
    check_opener,
    check_ai_isms,
    check_robotic_phrases,
    check_question_count,
    check_either_or_question,
    check_asks_for_details,
    check_no_markdown,
    check_emoji,
    check_length,
    check_reasoning_leak,
    check_repetition,
)


def run_checks(ctx: TurnContext) -> list[CheckResult]:
    return [check(ctx) for check in CHECKS]
