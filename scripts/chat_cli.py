"""Terminal chat for testing the bot by hand, without WhatsApp.

Usage:
    python -m scripts.chat_cli                                   # Gemini (default)
    python -m scripts.chat_cli --model gemini-3.6-flash
    python -m scripts.chat_cli --provider claude                 # needs ANTHROPIC_API_KEY
    python -m scripts.chat_cli --provider openai                 # needs OPENAI_API_KEY

Commands inside the chat:
    /new              start a new chat (also re-reads the prompt files)
    /model NAME       switch model; starts a new chat
    /provider NAME    switch provider (claude, openai, gemini); starts a new chat
    /system           print the system prompt that would be sent now
    /save             save this chat to a UTF-8 text file
    /help             show the commands
    /quit             exit
"""

import argparse
import asyncio
import logging
import sys
from datetime import datetime
from pathlib import Path

from app.bot.chat_session import create_session
from app.bot.prompt_loader import SUPPORTED_PROVIDERS, PromptConfigError
from app.bot.turn_hint import build_turn_hint
from app.core.exceptions import AppException, ProviderNotConfiguredError
from scripts._console import use_utf8_console

CHATS_DIR = Path(__file__).resolve().parent.parent / "evals" / "results" / "chats"
HELP = "Commands: /new  /model NAME  /provider NAME  /system  /save  /help  /quit"
API_KEY_NAMES = {
    "claude": "ANTHROPIC_API_KEY",
    "openai": "OPENAI_API_KEY",
    "gemini": "GEMINI_API_KEY",
}


class TerminalChat:
    """State and commands of one interactive terminal chat."""

    def __init__(self, provider: str, model: str | None) -> None:
        self.provider = provider
        self.model = model  # None = use the model in the provider's settings.toml
        self.session = create_session(provider, model)

    def describe(self) -> str:
        bundle = self.session.bundle
        return f"{bundle.provider} · {bundle.settings.model} · prompt {bundle.version}"

    def start_new(self, provider: str, model: str | None) -> None:
        """Replace the session; the current one is kept if the new one can't be built."""
        self.session = create_session(provider, model)
        self.provider, self.model = provider, model
        print(f"(new chat: {self.describe()})\n")

    def handle_command(self, command: str, argument: str) -> None:
        if command in ("/new", "/reset"):
            self.start_new(self.provider, self.model)
        elif command == "/model" and argument:
            self.start_new(self.provider, argument)
        elif command == "/provider" and argument in SUPPORTED_PROVIDERS:
            self.start_new(argument, None)
        elif command == "/system":
            print(self.session.system_prompt(build_turn_hint(self.session.history)).text + "\n")
        elif command == "/save":
            self.save()
        else:
            print(f"{HELP}\n(providers: {', '.join(SUPPORTED_PROVIDERS)})\n")

    def save(self) -> None:
        if not self.session.history:
            print("(nothing to save yet)\n")
            return
        CHATS_DIR.mkdir(parents=True, exist_ok=True)
        path = CHATS_DIR / f"{datetime.now():%Y%m%d-%H%M%S}.txt"
        lines = [self.describe(), ""]
        lines += [
            f"{'you' if m.role == 'user' else 'bot'}> {m.content}" for m in self.session.history
        ]
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        print(f"(saved to {path})\n")

    async def send(self, text: str) -> None:
        reply = await self.session.send(text)
        usage = reply.result.usage or {}
        print(f"bot> {reply.text}")
        print(f"     [{reply.latency_ms / 1000:.1f}s · {usage.get('total_tokens', '?')} tokens]\n")


def explain(exc: AppException | PromptConfigError) -> str:
    """Error text for the terminal, naming the key to add when one is missing."""
    if isinstance(exc, ProviderNotConfiguredError):
        key = API_KEY_NAMES.get(exc.details["provider"], "the API key")
        return f"{exc.message} Add {key} to .env and try again."
    return str(exc)


async def run(chat: TerminalChat) -> None:
    print(f"Chatting with {chat.describe()}\n{HELP}\n")
    while True:
        try:
            text = (await asyncio.to_thread(input, "you> ")).strip()
        except (EOFError, KeyboardInterrupt):
            print()
            return
        if not text:
            continue

        command, _, argument = text.partition(" ")
        if command == "/quit":
            return
        try:
            if command.startswith("/"):
                chat.handle_command(command, argument.strip())
            else:
                await chat.send(text)
        except (AppException, PromptConfigError) as exc:
            print(f"(error: {explain(exc)})\n")


def main() -> None:
    parser = argparse.ArgumentParser(description="Chat with the bot in the terminal.")
    parser.add_argument("--provider", choices=SUPPORTED_PROVIDERS, default="gemini")
    parser.add_argument("--model", help="override the model from settings.toml")
    args = parser.parse_args()

    use_utf8_console()
    # Errors are shown in the chat itself, so hide the client libraries' log lines.
    logging.getLogger("integrations").setLevel(logging.CRITICAL + 1)
    try:
        asyncio.run(run(TerminalChat(args.provider, args.model)))
    except (AppException, PromptConfigError) as exc:
        sys.exit(f"error: {explain(exc)}")
    except KeyboardInterrupt:
        print()


if __name__ == "__main__":
    main()
