"""Per-turn hints rendered into the system prompt as ``{turn_hint}``.

General rules live in the prompt files. These hints state facts about *this*
turn that the model would otherwise have to work out, and small models often
get wrong: which script to reply in, and whether the bot just asked a question.
"""

from collections.abc import Sequence

from app.bot.language import build_language_hint
from app.bot.refusal import DECLINED_PLACEHOLDER
from app.integrations.base import ChatMessage

# The script note mirrors the latest message, which is wrong once the user has asked
# for a fixed language (LANG-10). Detecting such requests with patterns would be
# brittle across three languages, so the model is reminded to look for one.
PREFERENCE_HINT = (
    "If earlier in this chat the user asked you to always reply in a certain language, "
    "that request overrides the script note above."
)
QUESTION_HINT = (
    "Your previous reply already asked a question, so this reply must not ask one, "
    "unless you can't help without a missing detail."
)


def build_turn_hint(history: Sequence[ChatMessage], user_text: str | None = None) -> str:
    """Hints for the reply to ``user_text``, given the earlier ``history``."""
    # The placeholder for a declined message says nothing about the user's language.
    user_turns = [
        m.content for m in history if m.role == "user" and m.content != DECLINED_PLACEHOLDER
    ]
    if user_text is not None:
        user_turns.append(user_text)

    hints = [build_language_hint(user_turns)]
    if any(m.role == "user" for m in history):
        hints.append(PREFERENCE_HINT)
    if _last_reply_asked(history):
        hints.append(QUESTION_HINT)
    return " ".join(h for h in hints if h)


def _last_reply_asked(history: Sequence[ChatMessage]) -> bool:
    last_reply = next((m.content for m in reversed(history) if m.role == "assistant"), "")
    return "?" in last_reply
