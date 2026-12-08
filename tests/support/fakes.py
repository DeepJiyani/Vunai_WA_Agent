"""Stand-ins for WhatsApp and the model in tests: scripted answers, every call recorded."""

from collections import deque
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass, field

from app.integrations.base import AIGenerationResult, ChatMessage, ChatOptions, SystemPrompt
from app.integrations.fake_client import FakeAnswer, FakeClient
from app.integrations.whatsapp_client import Accepted, SendOutcome


@dataclass(frozen=True)
class SentText:
    to: str
    body: str
    ref: str | None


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
        message = SentText(to, body, ref)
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
        messages: list[ChatMessage],
        options: ChatOptions | None = None,
    ) -> AIGenerationResult:
        if self.during_call:
            await self.during_call()
        return await super().generate_chat(system, messages, options)
