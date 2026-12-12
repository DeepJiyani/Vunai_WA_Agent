"""The fixed texts of tasks and approvals, in Gujarati, Hindi and English.

Written by code, never by the model. As with the other fixed texts, no verb shows the
bot's gender. Drafts until the user approves them (Phase 6, build step 8).
"""

from typing import Literal

from app.db.repos.users import Language

TextKey = Literal[
    "approval",
    "approval_above",
    "button_approve",
    "button_cancel",
    "approved_done",
    "approval_cancelled",
    "approval_expired",
    "approval_failed",
    "not_active",
    "stop_all",
    "budget_used",
    "task_expired",
    "task_cancelled",
    "list_button",
    "update_notice",
    "otp_late",
]

TEXTS: dict[TextKey, dict[Language, str]] = {
    # The approval message: the summary code wrote, then Approve and Cancel.
    "approval": {
        "en": "Please approve this action:\n\n{summary}",
        "gu": "આ કામ માટે મંજૂરી આપો:\n\n{summary}",
        "hi": "इस काम के लिए मंज़ूरी दीजिए:\n\n{summary}",
    },
    "approval_above": {
        "en": "Approve the action above?",
        "gu": "ઉપરના કામ માટે મંજૂરી આપશો?",
        "hi": "ऊपर वाले काम के लिए मंज़ूरी देंगे?",
    },
    "button_approve": {"en": "Approve", "gu": "મંજૂર", "hi": "मंज़ूर"},
    "button_cancel": {"en": "Cancel", "gu": "રદ કરો", "hi": "रद्द करें"},
    "approved_done": {
        "en": "Done: {summary}",
        "gu": "થઈ ગયું: {summary}",
        "hi": "हो गया: {summary}",
    },
    "approval_cancelled": {
        "en": "Okay, cancelled. Nothing was done.",
        "gu": "ઠીક છે, રદ કર્યું. કંઈ કરવામાં આવ્યું નથી.",
        "hi": "ठीक है, रद्द कर दिया। कुछ नहीं किया गया।",
    },
    "approval_expired": {
        "en": "This approval has expired, so nothing was done. Ask again if you still want it.",
        "gu": "આ મંજૂરીનો સમય પૂરો થઈ ગયો, એટલે કંઈ કરવામાં આવ્યું નથી. હજી જોઈતું હોય તો ફરી કહેજો.",
        "hi": "इस मंज़ूरी का समय खत्म हो गया, इसलिए कुछ नहीं किया गया। अब भी चाहिए तो फिर से कहिए।",
    },
    "approval_failed": {
        "en": "This could not be done, so nothing was changed: {reason}",
        "gu": "આ થઈ શક્યું નહીં, એટલે કંઈ બદલાયું નથી: {reason}",
        "hi": "यह नहीं हो सका, इसलिए कुछ नहीं बदला: {reason}",
    },
    "not_active": {
        "en": "This is no longer active.",
        "gu": "આ હવે ચાલુ નથી.",
        "hi": "यह अब चालू नहीं है।",
    },
    # STOP ALL: every task stopped; reminders stay.
    "stop_all": {
        "en": "Stopped {count} task(s). Reminders are not affected.",
        "gu": "{count} કામ બંધ કર્યાં. રિમાઇન્ડર ચાલુ રહેશે.",
        "hi": "{count} काम बंद कर दिए गए। रिमाइंडर चालू रहेंगे।",
    },
    # A task that ran out of its budget or its days; "{done}" lists what was done.
    "budget_used": {
        "en": 'The task "{goal}" was stopped: it needed more steps than allowed. {done}',
        "gu": '"{goal}" કામ બંધ કર્યું: તેમાં મંજૂરી કરતાં વધુ સ્ટેપ લાગ્યાં. {done}',
        "hi": '"{goal}" काम बंद कर दिया गया: इसमें तय सीमा से ज़्यादा स्टेप लगे। {done}',
    },
    "task_expired": {
        "en": 'The task "{goal}" was stopped after 7 days without finishing. {done}',
        "gu": '"{goal}" કામ 7 દિવસમાં પૂરું ન થયું, એટલે બંધ કર્યું. {done}',
        "hi": '"{goal}" काम 7 दिन में पूरा नहीं हुआ, इसलिए बंद कर दिया गया। {done}',
    },
    "task_cancelled": {
        "en": 'The task "{goal}" is cancelled.',
        "gu": '"{goal}" કામ રદ કર્યું.',
        "hi": '"{goal}" काम रद्द कर दिया गया।',
    },
    # The button that opens a list of more than three options (at most 20 characters).
    "list_button": {"en": "Choose", "gu": "પસંદ કરો", "hi": "चुनिए"},
    # The text of the update_v3 template, sent when a result waits outside the window.
    "update_notice": {
        "en": "Update on your request: {goal}. Reply to see the result.",
        "gu": "તમારી વિનંતી પર અપડેટ: {goal}. પરિણામ જોવા માટે જવાબ આપો.",
        "hi": "आपके अनुरोध पर अपडेट: {goal}। नतीजा देखने के लिए जवाब दीजिए।",
    },
    "otp_late": {
        "en": "That code came too late, so it was not used. It has been hidden.",
        "gu": "એ કોડ મોડો આવ્યો, એટલે વાપર્યો નથી. તેને છુપાવી દીધો છે.",
        "hi": "वह कोड देर से आया, इसलिए इस्तेमाल नहीं हुआ। उसे छिपा दिया गया है।",
    },
}


def text(key: TextKey, language: Language, **values: str) -> str:
    return TEXTS[key][language].format(**values)
