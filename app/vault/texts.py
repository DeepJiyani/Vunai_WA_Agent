"""The fixed texts of the vault and the Google account, and of the two web pages, in
Gujarati, Hindi and English.

Written by code, never by the model. No verb shows the bot's gender. Drafts until the
user approves them (Phase 7, build step 9).
"""

from typing import Literal

from app.db.repos.users import Language

TextKey = Literal[
    # WhatsApp
    "link_google",
    "link_login",
    "confirm_google",
    "confirm_login",
    "button_yes",
    "button_no",
    "confirmed_google",
    "confirmed_login",
    "rejected",
    "confirm_expired",
    "google_expired",
    "disconnected",
    "button_undo",
    "undone",
    "undo_late",
    "undo_offer",
    "undo_failed",
    # pages
    "page_title_google",
    "page_title_login",
    "page_for",
    "page_google_text",
    "page_google_button",
    "page_login_text",
    "field_site",
    "field_username",
    "field_password",
    "page_login_button",
    "page_invalid",
    "page_done",
    "page_google_refused",
    "page_error",
]

TEXTS: dict[TextKey, dict[Language, str]] = {
    "link_google": {
        "en": "Open this link to connect your Google account. It works once, for "
        "{minutes} minutes:\n{url}",
        "gu": "તમારું Google એકાઉન્ટ જોડવા આ લિંક ખોલો. તે એક જ વાર, {minutes} મિનિટ સુધી ચાલશે:\n{url}",
        "hi": "अपना Google अकाउंट जोड़ने के लिए यह लिंक खोलिए। यह एक ही बार, {minutes} मिनट "
        "तक चलेगा:\n{url}",
    },
    "link_login": {
        "en": "Open this link to save a login. Type the password there, never in this "
        "chat. It works once, for {minutes} minutes:\n{url}",
        "gu": "લૉગિન સાચવવા આ લિંક ખોલો. પાસવર્ડ ત્યાં જ લખજો, આ ચૅટમાં ક્યારેય નહીં. તે એક "
        "જ વાર, {minutes} મિનિટ સુધી ચાલશે:\n{url}",
        "hi": "लॉगिन सेव करने के लिए यह लिंक खोलिए। पासवर्ड वहीं लिखिए, इस चैट में कभी नहीं। "
        "यह एक ही बार, {minutes} मिनट तक चलेगा:\n{url}",
    },
    "confirm_google": {
        "en": "A Google account ({account}) was connected to your number. Is this you?",
        "gu": "તમારા નંબર સાથે એક Google એકાઉન્ટ ({account}) જોડાયું છે. શું આ તમે છો?",
        "hi": "आपके नंबर से एक Google अकाउंट ({account}) जोड़ा गया है। क्या यह आप हैं?",
    },
    "confirm_login": {
        "en": "A login for {site} ({username}) was saved for your number. Is this you?",
        "gu": "તમારા નંબર માટે {site} નું લૉગિન ({username}) સચવાયું છે. શું આ તમે છો?",
        "hi": "आपके नंबर के लिए {site} का लॉगिन ({username}) सेव किया गया है। क्या यह आप हैं?",
    },
    "button_yes": {"en": "Yes, it's me", "gu": "હા, હું જ છું", "hi": "हाँ, मैं ही हूँ"},
    "button_no": {"en": "No", "gu": "ના", "hi": "नहीं"},
    "confirmed_google": {
        "en": "Google is connected ({account}).",
        "gu": "Google જોડાઈ ગયું ({account}).",
        "hi": "Google जुड़ गया ({account})।",
    },
    "confirmed_login": {
        "en": "The login for {site} is saved.",
        "gu": "{site} નું લૉગિન સચવાઈ ગયું.",
        "hi": "{site} का लॉगिन सेव हो गया।",
    },
    "rejected": {
        "en": "Okay, it was removed. Nothing was kept.",
        "gu": "ઠીક છે, તે કાઢી નાખ્યું. કંઈ રાખ્યું નથી.",
        "hi": "ठीक है, उसे हटा दिया गया। कुछ भी नहीं रखा गया।",
    },
    "confirm_expired": {
        "en": "This was not confirmed in time, so it was removed. Ask again if you still want it.",
        "gu": "આ સમયસર પાકું ન થયું, એટલે કાઢી નાખ્યું. હજી જોઈતું હોય તો ફરી કહેજો.",
        "hi": "इसकी पुष्टि समय पर नहीं हुई, इसलिए इसे हटा दिया गया। अब भी चाहिए तो फिर से कहिए।",
    },
    "google_expired": {
        "en": "Google is disconnected: Google ends a test connection after 7 days. Ask "
        "to connect it again.",
        "gu": "Google છૂટું થઈ ગયું છે: ટેસ્ટ કનેક્શન Google 7 દિવસ પછી બંધ કરે છે. ફરી જોડવા માટે કહેજો.",
        "hi": "Google का कनेक्शन टूट गया है: टेस्ट कनेक्शन Google 7 दिन बाद बंद कर देता "
        "है। फिर से जोड़ने के लिए कहिए।",
    },
    "disconnected": {
        "en": "Google is disconnected, and its access was withdrawn.",
        "gu": "Google છૂટું કર્યું, અને તેની પરવાનગી પાછી ખેંચી લીધી.",
        "hi": "Google हटा दिया गया, और उसकी अनुमति वापस ले ली गई।",
    },
    "button_undo": {"en": "Undo", "gu": "પાછું કરો", "hi": "वापस करें"},
    "undone": {
        "en": "Undone: {summary}",
        "gu": "પાછું કર્યું: {summary}",
        "hi": "वापस कर दिया: {summary}",
    },
    "undo_late": {
        "en": "This can no longer be undone.",
        "gu": "હવે આ પાછું કરી શકાય નહીં.",
        "hi": "अब इसे वापस नहीं किया जा सकता।",
    },
    "undo_offer": {
        "en": "You can undo this: {label}",
        "gu": "આ પાછું કરી શકાય છે: {label}",
        "hi": "इसे वापस किया जा सकता है: {label}",
    },
    "undo_failed": {
        "en": "This could not be undone just now. Please try again in a minute.",
        "gu": "આ અત્યારે પાછું થઈ શક્યું નહીં. થોડી વાર પછી ફરી પ્રયાસ કરજો.",
        "hi": "यह अभी वापस नहीं हो सका। थोड़ी देर बाद फिर से कोशिश कीजिए।",
    },
    # --- the web pages ---
    "page_title_google": {
        "en": "Connect Google",
        "gu": "Google જોડો",
        "hi": "Google जोड़िए",
    },
    "page_title_login": {
        "en": "Save a login",
        "gu": "લૉગિન સાચવો",
        "hi": "लॉगिन सेव कीजिए",
    },
    "page_for": {
        "en": "This link is for the WhatsApp number {phone}.",
        "gu": "આ લિંક WhatsApp નંબર {phone} માટે છે.",
        "hi": "यह लिंक WhatsApp नंबर {phone} के लिए है।",
    },
    "page_google_text": {
        "en": "You will sign in on Google's own page. The assistant may then read your "
        "calendar and email, add and change events, write drafts, and send an email only "
        "after you approve it in WhatsApp.",
        "gu": "તમે Google ના પોતાના પેજ પર સાઇન ઇન કરશો. પછી આસિસ્ટન્ટ તમારું કૅલેન્ડર અને "
        "ઇમેઇલ વાંચી શકશે, ઇવેન્ટ ઉમેરી અને બદલી શકશે, ડ્રાફ્ટ લખી શકશે, અને ઇમેઇલ ફક્ત "
        "તમે WhatsApp માં મંજૂરી આપો પછી જ મોકલશે.",
        "hi": "आप Google के अपने पेज पर साइन इन करेंगे। फिर असिस्टेंट आपका कैलेंडर और ईमेल "
        "पढ़ सकेगा, इवेंट जोड़ और बदल सकेगा, ड्राफ़्ट लिख सकेगा, और ईमेल सिर्फ़ आपकी WhatsApp "
        "में मंज़ूरी के बाद ही भेजेगा।",
    },
    "page_google_button": {
        "en": "Continue to Google",
        "gu": "Google પર આગળ વધો",
        "hi": "Google पर आगे बढ़िए",
    },
    "page_login_text": {
        "en": "The password is stored encrypted. The assistant never shows it, not even to you.",
        "gu": "પાસવર્ડ એન્ક્રિપ્ટ કરીને સાચવાય છે. આસિસ્ટન્ટ તેને ક્યારેય બતાવતું નથી, તમને પણ નહીં.",
        "hi": "पासवर्ड एन्क्रिप्ट करके रखा जाता है। असिस्टेंट उसे कभी नहीं दिखाता, आपको भी नहीं।",
    },
    "field_site": {"en": "Website", "gu": "વેબસાઇટ", "hi": "वेबसाइट"},
    "field_username": {
        "en": "Username or email",
        "gu": "યુઝરનેમ અથવા ઇમેઇલ",
        "hi": "यूज़रनेम या ईमेल",
    },
    "field_password": {"en": "Password", "gu": "પાસવર્ડ", "hi": "पासवर्ड"},
    "page_login_button": {"en": "Save", "gu": "સાચવો", "hi": "सेव कीजिए"},
    "page_invalid": {
        "en": "This link is no longer valid. Ask the assistant on WhatsApp for a new one.",
        "gu": "આ લિંક હવે ચાલતી નથી. WhatsApp પર આસિસ્ટન્ટ પાસે નવી માંગો.",
        "hi": "यह लिंक अब नहीं चलता। WhatsApp पर असिस्टेंट से नया माँगिए।",
    },
    "page_done": {
        "en": "Done. Go back to WhatsApp and confirm it with the button there.",
        "gu": "થઈ ગયું. WhatsApp પર પાછા જાઓ અને ત્યાંના બટનથી પાકું કરો.",
        "hi": "हो गया। WhatsApp पर वापस जाइए और वहाँ के बटन से पुष्टि कीजिए।",
    },
    "page_google_refused": {
        "en": "Google was not connected. You can close this page.",
        "gu": "Google જોડાયું નથી. તમે આ પેજ બંધ કરી શકો છો.",
        "hi": "Google नहीं जुड़ा। आप यह पेज बंद कर सकते हैं।",
    },
    "page_error": {
        "en": "Something went wrong. Ask the assistant on WhatsApp for a new link.",
        "gu": "કંઈક ખોટું થયું. WhatsApp પર આસિસ્ટન્ટ પાસે નવી લિંક માંગો.",
        "hi": "कुछ गड़बड़ हो गई। WhatsApp पर असिस्टेंट से नया लिंक माँगिए।",
    },
}


def text(key: TextKey, language: str, **values: str) -> str:
    lang: Language = language if language in ("en", "gu", "hi") else "en"  # type: ignore[assignment]
    return TEXTS[key][lang].format(**values)
