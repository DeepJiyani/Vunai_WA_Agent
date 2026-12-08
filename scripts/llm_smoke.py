"""Prove what the chosen Gemini model can do before later phases rely on it.

Usage:
    python -m scripts.llm_smoke                              # AGENT_MODEL from config
    python -m scripts.llm_smoke --model gemini-3.6-flash
    python -m scripts.llm_smoke --embedding-model gemini-embedding-001
    python -m scripts.llm_smoke --list-models                # free call, no quota used

About 8 calls per run (7 generate, 1 embedding). It talks to the google-genai SDK
directly, because tools and JSON output join the bot's own client only in Phases 2 and 3.
Exit code 1 if a must-pass case fails. Record the results in docs/llm_limits.md.
"""

import argparse
import asyncio
import sys
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from google import genai
from google.genai import types
from pydantic import BaseModel

from app.core.config import get_settings
from app.integrations.throttle import RateLimiter
from scripts._console import use_utf8_console

NO_AUTO_CALLS = types.AutomaticFunctionCallingConfig(disable=True)

WEATHER = types.FunctionDeclaration(
    name="get_weather",
    description="Current weather for one city.",
    parameters_json_schema={
        "type": "object",
        "properties": {"city": {"type": "string", "description": "City name in English"}},
        "required": ["city"],
    },
)
REMINDER = types.FunctionDeclaration(
    name="create_reminder",
    description="Create a reminder for the user.",
    parameters_json_schema={
        "type": "object",
        "properties": {
            "text": {"type": "string"},
            "due": {"type": "string", "description": "ISO 8601 date and time"},
        },
        "required": ["text", "due"],
    },
)
TOOLS = [types.Tool(function_declarations=[WEATHER, REMINDER])]


class Fact(BaseModel):
    name: str
    city: str
    language: str


@dataclass
class Outcome:
    ok: bool
    detail: str


@dataclass
class Case:
    number: int
    title: str
    must_pass: bool
    run: Callable[[], Awaitable[Outcome]]


class Smoke:
    def __init__(self, client: genai.Client, model: str, embedding_model: str | None) -> None:
        self.client = client
        self.model = model
        self.embedding_model = embedding_model
        self.limiter = RateLimiter(rpm=10)

    async def generate(self, contents: Any, **config: Any) -> types.GenerateContentResponse:
        await self.limiter.wait()
        return await self.client.aio.models.generate_content(
            model=self.model, contents=contents, config=types.GenerateContentConfig(**config)
        )

    async def plain_text(self) -> Outcome:
        response = await self.generate("Reply with exactly one word: ready")
        text = (response.text or "").strip()
        return Outcome(bool(text), f"text={text[:40]!r}")

    async def one_tool_call(self) -> Outcome:
        response = await self.generate(
            "What is the weather in Ahmedabad right now?",
            tools=TOOLS,
            automatic_function_calling=NO_AUTO_CALLS,
        )
        calls = response.function_calls or []
        ok = len(calls) == 1 and calls[0].name == "get_weather"
        city = (calls[0].args or {}).get("city", "") if calls else ""
        ok = ok and "ahmedabad" in str(city).lower()
        return Outcome(ok, f"calls={[(c.name, c.args) for c in calls]}")

    async def two_tool_calls(self) -> Outcome:
        response = await self.generate(
            "Tell me the weather in Surat and in Rajkot. Call the tool once for each city.",
            tools=TOOLS,
            automatic_function_calling=NO_AUTO_CALLS,
        )
        calls = response.function_calls or []
        cities = sorted(str((c.args or {}).get("city", "")).lower() for c in calls)
        return Outcome(cities == ["rajkot", "surat"], f"calls={[(c.name, c.args) for c in calls]}")

    async def tool_result_round_trip(self) -> Outcome:
        question = types.Content(
            role="user", parts=[types.Part(text="What is the weather in Vadodara?")]
        )
        first = await self.generate(
            [question], tools=TOOLS, automatic_function_calling=NO_AUTO_CALLS
        )
        calls = first.function_calls or []
        if not calls or not first.candidates or first.candidates[0].content is None:
            return Outcome(False, "no tool call in the first reply")
        model_turn = first.candidates[0].content  # sent back unchanged: keeps thought signatures
        has_signature = any(p.thought_signature for p in model_turn.parts or [])
        result = types.Content(
            role="user",
            parts=[
                types.Part.from_function_response(
                    name=calls[0].name or "get_weather",
                    response={"temperature_c": 31, "condition": "sunny"},
                )
            ],
        )
        second = await self.generate(
            [question, model_turn, result], tools=TOOLS, automatic_function_calling=NO_AUTO_CALLS
        )
        text = (second.text or "").strip()
        return Outcome("31" in text, f"thought_signature={has_signature} final={text[:60]!r}")

    async def json_output(self) -> Outcome:
        response = await self.generate(
            "Extract: 'Hi, I am Meera from Surat and I prefer Gujarati.'",
            response_mime_type="application/json",
            response_schema=Fact,
        )
        parsed = response.parsed
        ok = isinstance(parsed, Fact) and parsed.city.lower() == "surat"
        return Outcome(ok, f"parsed={parsed!r}")

    async def tools_with_json(self) -> Outcome:
        try:
            response = await self.generate(
                "Extract: 'Hi, I am Meera from Surat and I prefer Gujarati.'",
                tools=TOOLS,
                automatic_function_calling=NO_AUTO_CALLS,
                response_mime_type="application/json",
                response_schema=Fact,
            )
        except Exception as exc:
            return Outcome(False, f"not supported: {type(exc).__name__}: {str(exc)[:120]}")
        return Outcome(
            True, f"supported; parsed={response.parsed!r} calls={response.function_calls}"
        )

    async def cut_off_reply(self) -> Outcome:
        response = await self.generate(
            "Write a 300-word story about a train journey.", max_output_tokens=16
        )
        candidate = response.candidates[0] if response.candidates else None
        reason = candidate.finish_reason if candidate else None
        feedback = response.prompt_feedback.block_reason if response.prompt_feedback else None
        detail = (
            f"finish_reason={reason} text_len={len(response.text or '')} "
            f"prompt_block_reason={feedback}; a blocked prompt shows prompt_feedback.block_reason "
            "and no candidates (not provoked here)"
        )
        return Outcome(reason == types.FinishReason.MAX_TOKENS, detail)

    async def embedding(self) -> Outcome:
        model = self.embedding_model or await self.first_embedding_model()
        if not model:
            return Outcome(False, "no embedding model available to this key")
        await self.limiter.wait()
        result = await self.client.aio.models.embed_content(
            model=model, contents="મને કાલે સવારે યાદ કરાવજે"
        )
        values = result.embeddings[0].values if result.embeddings else None
        return Outcome(bool(values), f"model={model} dimensions={len(values or [])}")

    async def first_embedding_model(self) -> str | None:
        async for model in await self.client.aio.models.list():
            if "embedContent" in (model.supported_actions or []):
                return (model.name or "").removeprefix("models/")
        return None

    def cases(self) -> list[Case]:
        return [
            Case(1, "plain text reply", True, self.plain_text),
            Case(2, "one tool call, automatic execution off", True, self.one_tool_call),
            Case(3, "two tool calls in one reply", True, self.two_tool_calls),
            Case(4, "tool result sent back, final text", True, self.tool_result_round_trip),
            Case(5, "JSON output matching a schema", True, self.json_output),
            Case(6, "tools and JSON output together", False, self.tools_with_json),
            Case(7, "cut-off reply (tiny token limit)", False, self.cut_off_reply),
            Case(8, "embedding", True, self.embedding),
        ]


async def list_models(client: genai.Client) -> None:
    async for model in await client.aio.models.list():
        actions = ",".join(model.supported_actions or [])
        print(f"{(model.name or '').removeprefix('models/'):45} {actions}")


async def run(model: str, embedding_model: str | None) -> bool:
    settings = get_settings()
    client = genai.Client(api_key=settings.GEMINI_API_KEY)
    smoke = Smoke(client, model, embedding_model)
    print(f"Model: {model}\n")
    all_required_passed = True
    for case in smoke.cases():
        try:
            outcome = await case.run()
        except Exception as exc:
            outcome = Outcome(False, f"{type(exc).__name__}: {str(exc)[:200]}")
        if case.must_pass:
            label = "PASS" if outcome.ok else "FAIL"
            all_required_passed = all_required_passed and outcome.ok
        else:
            label = "INFO"
        print(f"{label}  {case.number}. {case.title}: {outcome.detail}")
    return all_required_passed


def main() -> None:
    use_utf8_console()
    settings = get_settings()
    parser = argparse.ArgumentParser(description="Gemini capability smoke test.")
    parser.add_argument("--model", default=settings.AGENT_MODEL)
    parser.add_argument("--embedding-model", default=None)
    parser.add_argument("--list-models", action="store_true")
    args = parser.parse_args()

    if not settings.GEMINI_API_KEY:
        sys.exit("GEMINI_API_KEY is not set in .env")
    if args.list_models:
        asyncio.run(list_models(genai.Client(api_key=settings.GEMINI_API_KEY)))
        return
    passed = asyncio.run(run(args.model, args.embedding_model))
    print("\nAll must-pass cases passed." if passed else "\nSome must-pass cases FAILED.")
    sys.exit(0 if passed else 1)


if __name__ == "__main__":
    main()
