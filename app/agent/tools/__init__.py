"""The tools of the agent, one module per topic."""

from app.agent.registry import Registry
from app.agent.tools.browse import Browse
from app.agent.tools.calendar import CalendarAccess, calendar_tools
from app.agent.tools.clock import CurrentTime
from app.agent.tools.gmail import MailAccess, gmail_tools
from app.agent.tools.language import SetLanguage
from app.agent.tools.memory import Forget, ListKnown, RecallMemory, Remember
from app.agent.tools.reminders import (
    CancelReminder,
    ListReminders,
    SetReminder,
    SnoozeReminder,
    UpdateReminder,
)
from app.agent.tools.tasks import task_tools
from app.agent.tools.vault import VaultAccess, vault_tools
from app.agent.tools.web import WebAccess, web_tools
from app.memory.embedder import Embedder

# Tools whose finished calls change the user's facts: their embeddings are made after
# the reply is sent.
CHANGE_FACTS = frozenset({"remember", "set_language"})


def default_registry(
    embedder: Embedder,
    web: WebAccess | None = None,
    calendar: CalendarAccess | None = None,
    mail: MailAccess | None = None,
    vault: VaultAccess | None = None,
    browse: Browse | None = None,
) -> Registry:
    """The tools users get; the web tools only with `web` (a search key is set), the
    Calendar and Gmail tools only with `calendar` and `mail` (a Google client and a
    vault key are set); the vault tools with `vault` (a vault key and a public address);
    ``browse`` only when the browser worker runs (``BROWSER_ENABLED``)."""
    return Registry(
        [
            Remember(),
            Forget(),
            RecallMemory(embedder),
            ListKnown(),
            SetLanguage(),
            CurrentTime(),
            SetReminder(),
            ListReminders(),
            UpdateReminder(),
            CancelReminder(),
            SnoozeReminder(),
            *task_tools(),
            *(web_tools(web) if web is not None else []),
            *(calendar_tools(calendar) if calendar is not None else []),
            *(gmail_tools(mail) if mail is not None else []),
            *(vault_tools(vault) if vault is not None else []),
            *([browse] if browse is not None else []),
        ]
    )
