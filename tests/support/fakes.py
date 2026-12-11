"""Stand-ins for WhatsApp and the model in tests: scripted answers, every call recorded."""

import json
from collections import deque
from collections.abc import Awaitable, Callable, Iterable, Sequence
from dataclasses import dataclass, field
from typing import Any

from app.integrations.base import (
    AIGenerationResult,
    ChatMessage,
    ChatOptions,
    SystemPrompt,
    Turn,
    system_text,
)
from app.integrations.fake_client import FAKE_MODEL, FakeAnswer, FakeCall, FakeClient, fake_result
from app.integrations.whatsapp_client import Accepted, SendOutcome
from app.memory import extractor, summarizer
from app.messaging.content import Button, ListMenu, Template


@dataclass(frozen=True)
class SentText:
    """One message that was sent: a text, a text with buttons, or a template."""

    to: str
    body: str  # the text; for a template, "template <name>/<language>"
    ref: str | None
    buttons: tuple[Button, ...] = ()
    template: Template | None = None
    menu: ListMenu | None = None


@dataclass
class FakeSender:
    """Answers sends from ``outcomes``, then accepts everything with a fresh message ID.

    ``during_send`` runs inside each send, before its outcome is returned: a test uses
    it for what happens "meanwhile" (a status update arrives, the lock is lost).
    """

    outcomes: Iterable[SendOutcome] = ()
    during_send: Callable[[SentText], Awaitable[None]] | None = None
    sent: list[SentText] = field(default_factory=list)
    read: list[tuple[str, bool]] = field(default_factory=list)

    def __post_init__(self) -> None:
        self._outcomes = deque(self.outcomes)

    async def send_text(self, to: str, body: str, *, ref: str | None = None) -> SendOutcome:
        return await self._send(SentText(to, body, ref))

    async def send_buttons(
        self, to: str, body: str, buttons: Sequence[Button], *, ref: str | None = None
    ) -> SendOutcome:
        return await self._send(SentText(to, body, ref, buttons=tuple(buttons)))

    async def send_list(
        self, to: str, body: str, menu: ListMenu, *, ref: str | None = None
    ) -> SendOutcome:
        return await self._send(SentText(to, body, ref, menu=menu))

    async def send_template(
        self, to: str, template: Template, *, ref: str | None = None
    ) -> SendOutcome:
        body = f"template {template.name}/{template.language}"
        return await self._send(SentText(to, body, ref, template=template))

    async def _send(self, message: SentText) -> SendOutcome:
        self.sent.append(message)
        if self.during_send:
            await self.during_send(message)
        if self._outcomes:
            return self._outcomes.popleft()
        return Accepted(f"wamid.FAKE{len(self.sent)}")

    async def mark_read(self, wa_message_id: str, *, typing: bool = True) -> bool:
        self.read.append((wa_message_id, typing))
        return True


class HookedModel(FakeClient):
    """A fake model that runs ``during_call`` inside each call, before it answers."""

    def __init__(
        self,
        answers: Iterable[FakeAnswer] = (),
        *,
        during_call: Callable[[], Awaitable[None]] | None = None,
    ) -> None:
        super().__init__(answers)
        self.during_call = during_call

    async def generate_chat(
        self,
        system: str | SystemPrompt | None,
        messages: Sequence[Turn],
        options: ChatOptions | None = None,
    ) -> AIGenerationResult:
        if self.during_call:
            await self.during_call()
        return await super().generate_chat(system, messages, options)


class ClosingModel(FakeClient):
    """A fake model for session closes.

    The summary call and the facts call of a close run at the same time, so each is
    answered by what it asks for, not from the queue. Every other call is answered
    as ``FakeClient`` does. ``during_close`` runs once, inside the summary call.
    """

    def __init__(
        self,
        summary: str | Exception = "A summary.",
        facts: Sequence[dict[str, Any]] | str | Exception = (),
        *,
        during_close: Callable[[], Awaitable[None]] | None = None,
    ) -> None:
        super().__init__()
        self.summary = summary
        self.facts = facts
        self.during_close = during_close

    @property
    def summaries(self) -> list[FakeCall]:
        return [call for call in self.calls if call.system == summarizer.SUMMARY_PROMPT]

    @property
    def extractions(self) -> list[FakeCall]:
        return [call for call in self.calls if call.system == extractor.EXTRACT_PROMPT]

    @property
    def chats(self) -> list[FakeCall]:
        return [call for call in self.calls if call.options.json_schema is None]

    async def generate_chat(
        self,
        system: str | SystemPrompt | None,
        messages: Sequence[Turn],
        options: ChatOptions | None = None,
    ) -> AIGenerationResult:
        asked = system_text(system)
        answer: str | Exception
        if asked == summarizer.SUMMARY_PROMPT:
            answer = self.summary
            if isinstance(answer, str):
                answer = json.dumps({"summary": answer}, ensure_ascii=False)
        elif asked == extractor.EXTRACT_PROMPT:
            facts = self.facts
            if isinstance(facts, (str, Exception)):
                answer = facts
            else:
                answer = json.dumps({"facts": list(facts)}, ensure_ascii=False)
        else:
            return await super().generate_chat(system, messages, options)

        options = options or ChatOptions()
        chat = [turn for turn in messages if isinstance(turn, ChatMessage)]
        self.calls.append(FakeCall(asked, chat, options, list(messages)))
        if self.during_close and asked == summarizer.SUMMARY_PROMPT:
            hook, self.during_close = self.during_close, None
            await hook()
        if isinstance(answer, Exception):
            raise answer
        return fake_result(answer, model=options.model or FAKE_MODEL)
