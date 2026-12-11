"""Our WhatsApp message templates at Meta: their review status, and submitting a new one.

Usage:
    python -m scripts.templates --status                          # read only
    python -m scripts.templates --show reminder_check_v1          # the request; nothing sent
    python -m scripts.templates --submit reminder_check_v1        # asks Meta to review it

Submitting changes the WhatsApp Business account, so it is run only when you say so.
The wording comes from ``app/reminders/texts.py`` and ``app/tasks/texts.py``, the
same texts the bot sends inside the 24-hour window, so the template and the in-window
message always agree. The access token is read from .env and never printed.
"""

import argparse
import json
import sys
from typing import Any

import httpx

from app.core.config import get_settings
from app.reminders.texts import TEXTS
from app.tasks.texts import TEXTS as TASK_TEXTS
from scripts._console import use_utf8_console

LANGUAGES = ("en", "gu", "hi")
TIMEOUT_S = 60.0
EXAMPLE = {"en": "Drink water", "gu": "પાણી પીવું", "hi": "पानी पीना"}
UPDATE_EXAMPLE = {
    "en": "Gold price in Surat",
    "gu": "સુરતમાં સોનાનો ભાવ",
    "hi": "सूरत में सोने का भाव",
}


def reminder_check(language: str) -> dict[str, Any]:
    """``reminder_check_v1``: the reminder, the question, and Yes / No quick replies."""
    body = TEXTS["check"][language].replace("{text}", "{{1}}")  # type: ignore[index]
    return {
        "name": "reminder_check_v1",
        "language": language,
        "category": "UTILITY",
        "components": [
            {"type": "BODY", "text": body, "example": {"body_text": [[EXAMPLE[language]]]}},
            {
                "type": "BUTTONS",
                "buttons": [
                    {"type": "QUICK_REPLY", "text": TEXTS["button_yes"][language]},  # type: ignore[index]
                    {"type": "QUICK_REPLY", "text": TEXTS["button_no"][language]},  # type: ignore[index]
                ],
            },
        ],
    }


def update_notice(language: str) -> dict[str, Any]:
    """``update_v3``: a task's result waits; sent only outside the 24-hour window. It names
    the request ({{1}}): Meta classed the generic ``update_v1`` and ``update_v2`` as Marketing."""
    body = TASK_TEXTS["update_notice"][language].replace("{goal}", "{{1}}")  # type: ignore[index]
    return {
        "name": "update_v3",
        "language": language,
        "category": "UTILITY",
        "components": [
            {"type": "BODY", "text": body, "example": {"body_text": [[UPDATE_EXAMPLE[language]]]}}
        ],
    }


TEMPLATES = {"reminder_check_v1": reminder_check, "update_v3": update_notice}


def endpoint() -> tuple[str, dict[str, str]]:
    settings = get_settings()
    if not settings.WHATSAPP_ACCOUNT_ID or not settings.META_ACCESS_TOKEN:
        sys.exit("error: WHATSAPP_ACCOUNT_ID and META_ACCESS_TOKEN must be set in .env")
    version = settings.META_GRAPH_API_VERSION.strip("/")
    base = settings.META_GRAPH_BASE_URL.rstrip("/")
    url = f"{base}/{version}/{settings.WHATSAPP_ACCOUNT_ID.strip()}/message_templates"
    return url, {"Authorization": f"Bearer {settings.META_ACCESS_TOKEN}"}


def existing() -> list[dict[str, Any]]:
    """Every template of the account, with its language, status and category."""
    url, headers = endpoint()
    response = httpx.get(
        url,
        params={"fields": "name,language,status,category", "limit": 100},
        headers=headers,
        timeout=TIMEOUT_S,
    )
    response.raise_for_status()
    return list(response.json().get("data", []))


def status() -> None:
    for item in sorted(existing(), key=lambda t: (t["name"], t["language"])):
        print(f"{item['name']:22} {item['language']:4} {item['status']:10} {item['category']}")


def submit(name: str) -> None:
    """Submit every language of `name` that Meta does not have yet."""
    url, headers = endpoint()
    have = {t["language"] for t in existing() if t["name"] == name}
    for language in LANGUAGES:
        if language in have:
            print(f"{name} {language}: already submitted")
            continue
        response = httpx.post(
            url, json=TEMPLATES[name](language), headers=headers, timeout=TIMEOUT_S
        )
        answer = response.json()
        if response.is_success:
            print(f"{name} {language}: submitted, status {answer.get('status')}, "
                  f"category {answer.get('category')}")  # fmt: skip
        else:
            print(f"{name} {language}: refused: {answer.get('error', {}).get('message')}")


def main() -> None:
    parser = argparse.ArgumentParser(description="WhatsApp message templates at Meta.")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--status", action="store_true", help="list the templates and their review")
    group.add_argument("--show", choices=sorted(TEMPLATES), help="print a template's request")
    group.add_argument("--submit", choices=sorted(TEMPLATES), help="submit a template for review")
    args = parser.parse_args()
    use_utf8_console()
    if args.status:
        status()
    elif args.show:
        for language in LANGUAGES:
            print(json.dumps(TEMPLATES[args.show](language), ensure_ascii=False, indent=2))
    else:
        submit(args.submit)


if __name__ == "__main__":
    main()
