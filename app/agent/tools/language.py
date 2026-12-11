"""``set_language``: the language the user wants replies in, from now on.

It sets ``users.language`` (the fixed texts follow it) and keeps one preference fact
"Wants replies in ..." (the model reads it in its instructions), in one transaction,
so the two always agree.
"""

from typing import Any, Literal

from pydantic import BaseModel, Field

from app.agent.registry import Report, Tool, ToolContext, ToolOutput
from app.db.pool import Connection
from app.db.repos import memories, users
from app.db.repos.users import Language

FACT_START = "Wants replies in "
ENGLISH_NAMES: dict[Language, str] = {"gu": "Gujarati", "hi": "Hindi", "en": "English"}
# How the language is named in the user's report line, in that language.
OWN_NAMES: dict[Language, str] = {"gu": "ગુજરાતી", "hi": "हिन्दी", "en": "English"}


class LanguageArgs(BaseModel):
    language: Literal["gu", "hi", "en"] = Field(description="gu: Gujarati, hi: Hindi, en: English.")


class SetLanguage(Tool[LanguageArgs]):
    name = "set_language"
    description = (
        "Set the language the user wants all replies in from now on. Use it only when the "
        "user asks for a language for good (e.g. 'always reply in English'), not when they "
        "simply write in another language."
    )
    args = LanguageArgs
    risk = "WRITE"
    transactional = True
    timeout_s = 5.0

    def redact(self, args: LanguageArgs) -> dict[str, Any]:
        return {"language": args.language}

    def summary(self, args: LanguageArgs, timezone: str) -> str:
        return f"Reply in {ENGLISH_NAMES[args.language]} from now on"

    async def apply(self, conn: Connection, ctx: ToolContext, args: LanguageArgs) -> ToolOutput:
        language: Language = args.language
        await users.set_language(conn, ctx.user_id, language)
        text = FACT_START + ENGLISH_NAMES[language]
        stored = await memories.list_for_user(conn, ctx.user_id, ["preference"])
        earlier = [fact for fact in stored if fact.text.startswith(FACT_START)]
        if earlier:
            await memories.replace(
                conn,
                earlier[0].id,
                user_id=ctx.user_id,
                kind="preference",
                text=text,
                importance=5,
                source_session_id=ctx.session_id,
            )
            await memories.delete(conn, ctx.user_id, [fact.id for fact in earlier[1:]])
        else:
            await memories.add(
                conn,
                user_id=ctx.user_id,
                kind="preference",
                text=text,
                importance=5,
                source_session_id=ctx.session_id,
                tool_key=ctx.key,
            )
        return ToolOutput(
            payload={"language": ENGLISH_NAMES[language], "saved": True},
            digest_line=f"Language set: {text}",
            report=Report("language", OWN_NAMES[language]),
        )
