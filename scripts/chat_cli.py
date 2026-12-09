"""Terminal chat for testing the bot by hand, without WhatsApp.

Usage:
    python -m scripts.chat_cli                                   # Gemini (default)
    python -m scripts.chat_cli --model gemini-3.6-flash
    python -m scripts.chat_cli --provider claude                 # needs ANTHROPIC_API_KEY
    python -m scripts.chat_cli --provider openai                 # needs OPENAI_API_KEY
    python -m scripts.chat_cli --agent                           # Gemini with the tools

With --agent every message goes through the agent loop, as on WhatsApp: the model may
use the tools (remember, forget, ...), on a throwaway schema of the test database that
is dropped when the chat ends. The tool calls of each reply are shown under it.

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

from app.agent.tools import default_registry
from app.bot.chat_session import SessionTools, create_session
from app.bot.prompt_loader import SUPPORTED_PROVIDERS, PromptConfigError
from app.bot.turn_hint import build_turn_hint
from app.core.config import get_settings
from app.core.exceptions import AppException, ProviderNotConfiguredError
from app.db.pool import create_pool
from app.db.repos import users
from app.memory.embedder import Embedder
from app.services.ai_service import AIService
from evals.memory_runner import EvalLimiter, throwaway_schema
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

    def __init__(self, provider: str, model: str | None, tools: SessionTools | None = None) -> None:
        self.provider = provider
        self.model = model  # None = use the model in the provider's settings.toml
        self.tools = tools
        self.session = create_session(provider, model)
        self.session.tools = tools

    def describe(self) -> str:
        bundle = self.session.bundle
        tools = " · with tools" if self.tools else ""
        return f"{bundle.provider} · {bundle.settings.model} · prompt {bundle.version}{tools}"

    def start_new(self, provider: str, model: str | None) -> None:
        """Replace the session; the current one is kept if the new one can't be built."""
        self.session = create_session(provider, model)
        self.session.tools = self.tools if provider == "gemini" else None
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
        if self.session.tools is not None:
            print(f"     [tools: {', '.join(self.session.last_calls) or 'none'}]")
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


async def run_with_tools(provider: str, model: str | None) -> None:
    """The chat with the tools, on a throwaway schema dropped at the end."""
    settings = get_settings()
    if not settings.DATABASE_URL or not settings.TEST_DATABASE_URL:
        sys.exit("error: --agent needs DATABASE_URL and TEST_DATABASE_URL (scripts.init_env).")
    main_pool = await create_pool(settings.DATABASE_URL, app_name="wa_agent_chat_cli", max_size=2)
    try:
        limiter = EvalLimiter(main_pool, settings.LLM_LIMITS)
        async with throwaway_schema(settings.TEST_DATABASE_URL) as (pool, _):
            async with pool.acquire() as conn:
                user = await users.invite(conn, phone="919800000001")
            client = AIService(settings).get_provider_client("gemini")
            embedder = Embedder(
                client, limiter, settings.EMBEDDING_MODEL, settings.EMBEDDING_DIMENSIONS
            )
            tools = SessionTools(default_registry(embedder), pool, user.id)
            await run(TerminalChat(provider, model, tools))
    finally:
        await main_pool.close()


def main() -> None:
    parser = argparse.ArgumentParser(description="Chat with the bot in the terminal.")
    parser.add_argument("--provider", choices=SUPPORTED_PROVIDERS, default="gemini")
    parser.add_argument("--model", help="override the model from settings.toml")
    parser.add_argument("--agent", action="store_true", help="Gemini with the agent's tools")
    args = parser.parse_args()
    if args.agent and args.provider != "gemini":
        parser.error("--agent works with Gemini only")

    use_utf8_console()
    # Errors are shown in the chat itself, so hide the client libraries' log lines.
    logging.getLogger("integrations").setLevel(logging.CRITICAL + 1)
    try:
        if args.agent:
            asyncio.run(run_with_tools(args.provider, args.model))
        else:
            asyncio.run(run(TerminalChat(args.provider, args.model)))
    except (AppException, PromptConfigError) as exc:
        sys.exit(f"error: {explain(exc)}")
    except KeyboardInterrupt:
        print()


if __name__ == "__main__":
    main()
