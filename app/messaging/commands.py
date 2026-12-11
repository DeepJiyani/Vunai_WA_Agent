"""Commands that code handles, never the model: STOP, START, "delete my data", the YES
that confirms a deletion, and STOP ALL (Phase 6), which stops every task and leaves the
bot and the reminders running.

A command counts only when it is the whole message, after removing capitals, extra
spaces and end punctuation. "Can you delete my data from my phone?" is ordinary chat.
"""

import re
import unicodedata
from typing import Literal

Command = Literal["stop", "start", "delete", "yes", "stop_all"]

PHRASES: dict[Command, frozenset[str]] = {
    "stop": frozenset({"stop", "stop karo", "bandh karo", "band karo", "બંધ કરો", "बंद करो"}),
    "start": frozenset({"start", "sharu karo", "shuru karo", "શરૂ કરો", "शुरू करो"}),
    "delete": frozenset(
        {
            "delete my data",
            "delete all my data",
            "maro data delete karo",
            "mera data delete karo",
            "મારો ડેટા ડિલીટ કરો",
            "मेरा डेटा डिलीट करो",
        }
    ),
    "yes": frozenset({"yes", "haa", "ha", "haan", "હા", "हाँ", "हां"}),
    "stop_all": frozenset(
        {
            "stop all",
            "stop all tasks",
            "badhu bandh karo",
            "badhu band karo",
            "sab band karo",
            "sab bandh karo",
            "બધું બંધ કરો",
            "सब बंद करो",
        }
    ),
}
END_PUNCTUATION = ".!?।,;:…"

# Words that suggest the user wants to stop the bot or erase their data without
# having sent an exact command.
_STOP_WORDS = frozenset({"stop", "unsubscribe", "bandh", "band", "બંધ", "बंद"})
_DATA_WORDS = frozenset(
    {"data", "ડેટા", "डेटा", "history", "chats", "messages", "memory", "information", "info"}
)
_DELETE_WORDS = frozenset(
    {
        "delete",
        "erase",
        "remove",
        "wipe",
        "clear",
        "forget",
        "hata",
        "hatao",
        "hatavo",
        "mitao",
        "mita",
        "kadhi",
        "kaadhi",
        "bhuli",
        "bhool",
        "ડિલીટ",
        "કાઢી",
        "ભૂલી",
        "डिलीट",
        "हटा",
        "हटाओ",
        "मिटा",
        "मिटाओ",
        "भूल",
    }
)
# Gujarati and Devanagari vowel signs are not "word characters" to Python.
_WORD = re.compile(r"[\wऀ-ॿ઀-૿]+")

PRIVACY_HINT = (
    "If the user is asking you to stop messaging them or to delete what is stored about "
    "them: you cannot do that yourself. Tell them to send exactly STOP, or exactly "
    "DELETE MY DATA, as a message of its own, and never say that anything was stopped "
    "or deleted."
)
NOT_CONFIRMED_NOTE = (
    "A moment ago the user asked to delete their data and was told to reply YES to "
    "confirm. They did not confirm, so nothing was deleted. Do not say that anything "
    "was deleted."
)


def normalise(text: str) -> str:
    """A message as commands are compared: one case, single spaces, no end punctuation."""
    text = unicodedata.normalize("NFC", text)
    return " ".join(text.split()).casefold().rstrip(END_PUNCTUATION + " ")


def detect(text: str) -> Command | None:
    """The command this message is, if the whole message is one."""
    said = normalise(text)
    for command, phrases in PHRASES.items():
        if said in phrases:
            return command
    return None


def privacy_hint(text: str) -> str | None:
    """A note for the model when a message looks like a wish to stop or to erase data
    but is not a command: without it, the model might claim a deletion that never
    happened."""
    if detect(text) is not None:
        return None
    words = set(_WORD.findall(normalise(text)))
    wants_stop = bool(words & _STOP_WORDS)
    wants_delete = bool(words & _DATA_WORDS) and bool(words & _DELETE_WORDS)
    return PRIVACY_HINT if wants_stop or wants_delete else None
