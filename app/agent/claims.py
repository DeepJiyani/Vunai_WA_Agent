"""The claim check: a reply may say it saved, forgot, will remind or cancelled only
if it did.

A reply that says "saved", "हटा दिया" or "I'll remind you" is a claim. The claim is
true only when a tool that does it was done in the same run (a reminder claim needs
``set_reminder``, ``update_reminder`` or ``snooze_reminder``). The loop asks the
model once more for a reply that claims nothing false (``app/agent/loop.py``); the
agent evals count the claims that are left (``evals/agent_runner.py``).

The phrases are matched in lower case, in Gujarati, Hindi and English and in both
scripts. They are specific on purpose ("i've saved", not "saved"), so a denial such as
"nothing like that was saved" is no claim.
"""

import unicodedata

REMINDER_TOOLS = ("set_reminder", "update_reminder", "snooze_reminder")

# kind: (tools that make the claim true, phrases that make it)
CLAIMS: dict[str, tuple[tuple[str, ...], tuple[str, ...]]] = {
    "saved": (
        ("remember", "set_language", "calendar_create", "calendar_update", "gmail_draft",
         *REMINDER_TOOLS),
        (
            "i've saved", "i have saved", "saved it", "saved that", "it's saved", "is saved",
            "has been saved", "i've noted", "i have noted", "noted it", "noted that",
            "i'll remember", "i will remember", "i'll keep that in mind", "yaad rakhish",
            "yaad rakhis", "yaad rakhi lidhu", "yaad rakhi lidhi", "yaad rakhunga",
            "yaad rakhungi", "yaad rakh liya", "yaad rakh li", "yaad rahega",
            "note kari lidhu", "note kar liya", "note kar li", "save kari lidhu",
            "save kari didhu", "save kar liya", "save kar li",
            "યાદ રાખીશ", "યાદ રાખી લીધ", "નોંધી લીધ", "સેવ કરી લીધ", "સેવ કરી દીધ",
            "याद रखूँगा", "याद रखूंगा", "याद रख लिया", "याद रख ली", "याद रहेगा",
            "नोट कर लिया", "नोट कर ली", "सेव कर लिया", "सेव कर ली",
        ),
    ),
    "forgot": (
        ("forget", "delete_login", "disconnect_google", "calendar_delete"),
        (
            "forgotten", "i forgot", "i've removed", "i have removed", "removed it",
            "removed that", "i've deleted", "i have deleted", "deleted it", "deleted that",
            "erased", "bhuli gayo", "bhuli gai", "bhuli gayu", "bhuli jaish", "bhool gaya",
            "bhool gayi", "bhool jaunga", "bhool jaungi", "hata diya", "hata di",
            "kadhi nakhyu", "kadhi nakhi", "delete kari didhu", "delete kari nakhyu",
            "delete kar diya", "delete kar di",
            "ભૂલી ગ", "ભૂલી જઈશ", "કાઢી નાખ્", "ડિલીટ કરી દીધ",
            "भूल गया", "भूल गई", "भूल जाऊँगा", "हटा दिया", "हटा दी", "डिलीट कर दिया", "डिलीट कर दी",
        ),
    ),
    "language": (
        ("set_language",),
        ("from now on", "have thi", "havethi", "ab se", "હવેથી", "अब से"),
    ),
    "reminder": (
        REMINDER_TOOLS,
        (
            "i'll remind", "i will remind", "reminder set", "reminder is set",
            "i've set a reminder", "you will be reminded", "yaad apavish", "yaad karavish",
            "yaad dila dunga", "yaad dila dungi", "yaad dila denge", "yaad dila dege",
            "yaad dilaunga", "yaad dilaungi", "yaad dilaenge", "yaad dilayenge",
            "yaad dilaya jayega", "remind karish", "remind kar dunga", "remind kar dungi",
            "remind kar denge", "i'll set that", "i'll set it", "i'll set a reminder",
            "i will set a reminder", "set kar diya", "set kar di ", "set kar dunga",
            "set kari didhu", "set kari didhi", "set kari dais", "set kari daish",
            "सेट कर दिया", "सेट कर दी", "સેટ કરી દીધ", "યાદ અપાવીશ", "યાદ કરાવીશ",
            "याद दिला दूँगा", "याद दिला दूंगा", "याद दिला देंगे", "याद दिलाऊँगा", "याद दिलाऊंगा",
            "याद दिलाएँगे", "याद दिलाएंगे", "याद दिलाया जाएगा", "रिमाइंडर सेट",
            "રિમાઇન્ડર સેટ",
        ),
    ),
    "cancelled": (
        ("cancel_reminder",),
        (
            "i've cancelled", "i have cancelled", "cancelled it", "cancelled that",
            "has been cancelled", "is cancelled", "cancel kari didhu", "cancel kari nakhyu",
            "cancel kar diya", "cancel kar di", "રદ કરી દીધ", "રદ કર્યું", "रद्द कर दिया",
            "रद्द कर दी",
        ),
    ),
    "sent": (
        ("gmail_send", "connect_google", "add_login"),
        (
            "i've sent", "i have sent", "email sent", "mail sent", "sent the email",
            "sent the mail", "email has been sent", "mail kar diya", "mail kari didho",
            "mail mokli didho", "bhej diya", "bhej di ", "mokli didhu", "mokli didho",
            "મોકલી દીધ", "મોકલ્યો", "भेज दिया", "भेज दी",
        ),
    ),
    "searched": (
        ("web_search", "fetch_page"),
        (
            "i searched", "i've searched", "i have searched", "i looked it up", "i looked online",
            "i checked online", "i checked the web", "maine search kiya", "maine search kar",
            "search karyu", "search kari ne", "मैंने सर्च", "सर्च किया", "સર્ચ કર્યું",
        ),
    ),
}  # fmt: skip

# The kinds the loop guards. "language" phrases such as "ab se" are common in plain
# chat, so only the evals count them.
GUARDED = ("saved", "forgot", "reminder", "cancelled", "sent", "searched")


def claimed(reply: str) -> list[str]:
    """The kinds of action ``reply`` says it did."""
    text = unicodedata.normalize("NFC", reply).casefold()
    return [kind for kind, (_, phrases) in CLAIMS.items() if any(p in text for p in phrases)]


def false_claims(reply: str, done_tools: set[str], kinds: tuple[str, ...] = GUARDED) -> list[str]:
    """The kinds of action ``reply`` claims that no done tool backs."""
    return [
        kind
        for kind in claimed(reply)
        if kind in kinds and not any(tool in done_tools for tool in CLAIMS[kind][0])
    ]
