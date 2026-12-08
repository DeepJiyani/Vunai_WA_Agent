"""Post signed WhatsApp webhooks to the local API, as Meta would.

Usage:
    python -m scripts.simulate_webhook --text "kem cho"
    python -m scripts.simulate_webhook --text "hi" --burst 3          # three quick messages
    python -m scripts.simulate_webhook --type image --text "my bill"  # caption
    python -m scripts.simulate_webhook --text "this one" --reply-to wamid.X
    python -m scripts.simulate_webhook --from 919800000000 --text "hello"
    python -m scripts.simulate_webhook --bsuid IN.ABC --no-phone --text "hi"
    python -m scripts.simulate_webhook --status delivered --id wamid.X [--ref ob:1:1:abcd]

Signs with WHATSAPP_APP_SECRET from .env. The default sender is a test number;
invite it first (python -m scripts.add_user --phone 15551234567) to get model replies.
Pair it with LLM_PROVIDER=fake and WHATSAPP_DRY_RUN=true to test without quota or Meta.
"""

import argparse
import sys
import time

import httpx

from app.core.config import get_settings
from scripts import _webhooks as wh
from scripts._console import use_utf8_console

TYPES = ["text", "interactive", "list", "button", "image", "video", "document", "audio"]
TYPES += ["sticker", "reaction"]
WEBHOOK_PATH = "/api/v1/whatsapp/webhook"


def post(url: str, body: dict, secret: str) -> None:
    raw = wh.encode(body)
    response = httpx.post(url, content=raw, headers=wh.signed_headers(raw, secret), timeout=10)
    print(f"{response.status_code} {response.text}")


def main() -> None:
    use_utf8_console()
    parser = argparse.ArgumentParser(description="Post signed test webhooks to the API.")
    parser.add_argument("--url", default="http://127.0.0.1:8000")
    parser.add_argument("--text", default="Hi")
    parser.add_argument("--type", choices=TYPES, default="text")
    parser.add_argument("--from", dest="phone", default=wh.TEST_PHONE)
    parser.add_argument("--no-phone", action="store_true", help="send without a phone number")
    parser.add_argument("--bsuid", help="business-scoped user ID to include")
    parser.add_argument("--reply-to", help="quote this message ID")
    parser.add_argument("--burst", type=int, default=1, help="send N messages 0.5 s apart")
    parser.add_argument("--status", choices=["sent", "delivered", "read", "failed"])
    parser.add_argument("--id", help="message ID for --status")
    parser.add_argument("--ref", help="biz_opaque_callback_data for --status")
    parser.add_argument("--error-code", type=int, help="error code for --status failed")
    args = parser.parse_args()

    secret = get_settings().WHATSAPP_APP_SECRET
    if not secret:
        sys.exit("WHATSAPP_APP_SECRET is not set in .env")
    url = args.url.rstrip("/") + WEBHOOK_PATH

    if args.status:
        if not args.id:
            sys.exit("--status needs --id")
        item = wh.status_item(
            message_id=args.id, status=args.status, ref=args.ref, error_code=args.error_code
        )
        post(url, wh.statuses_body(item), secret)
        return

    phone = None if args.no_phone else args.phone
    for number in range(1, args.burst + 1):
        text = args.text if args.burst == 1 else f"{args.text} ({number}/{args.burst})"
        item = wh.message_item(
            kind=args.type, text=text, phone=phone, wa_user_id=args.bsuid, reply_to=args.reply_to
        )
        body = wh.envelope({"contacts": [wh.contact(phone, args.bsuid)], "messages": [item]})
        print(f"{item['id']}: ", end="")
        post(url, body, secret)
        if number < args.burst:
            time.sleep(0.5)


if __name__ == "__main__":
    main()
