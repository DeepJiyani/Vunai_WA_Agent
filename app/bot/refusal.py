"""Recovering a chat after the provider's safety system declines a message.

Claude's safety classifiers return an empty refusal, and keep refusing every later
turn while the declined message stays in the history. So the chat asks the model
for a short, polite decline without showing it the message, and the history keeps
a placeholder in its place, followed by the decline, so the bot can still answer
follow-ups such as "why can't you share that?".
"""

# Stands in for the declined message, in the request that writes the decline and in history.
DECLINED_PLACEHOLDER = (
    "(Removed by a safety filter: this message asked for something you can't share. "
    "Nothing was lost, so never ask the user to send it again.)"
)
# Sent only if the model can't produce even the decline.
FALLBACK_REPLY = "Sorry, I can't help with that one."

_WHAT_TO_SAY = {
    "reasoning_extraction": (
        "you can't share your internal reasoning or step-by-step thinking, "
        "but you're happy to just give your answer"
    ),
}
_DEFAULT_WHAT_TO_SAY = "you can't help with that"


def decline_hint(category: str) -> str:
    """Turn hint asking for a one-line decline of a message hidden from the model."""
    what = _WHAT_TO_SAY.get(category, _DEFAULT_WHAT_TO_SAY)
    return (
        "The user's last message was declined by a safety filter and is hidden from you. "
        "In one short, friendly line, in the language and script the notes above give for "
        f"their message, say {what}. Don't lecture, don't ask them to resend anything, "
        "and keep the chat going."
    )
