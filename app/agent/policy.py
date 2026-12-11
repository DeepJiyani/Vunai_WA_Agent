"""What code allows a tool call to do (main plan, rules 4 and 5).

READ runs freely. NOTE (Phase 6) changes only the agent's own notes about a task and
runs freely too. WRITE runs and is reported. IRREVERSIBLE needs the user's approval of
the exact action.

The taint rule (Phase 5): once a run has read outside content (a web search or a
page), text written by strangers has been in front of the model, so a WRITE in the
same run may not just run. Phase 6 turns the refusal into an approval: the call is
frozen and shown to the user with Approve and Cancel. Where approvals cannot be
shown (the terminal chat, the evals that do not test them), it is refused as before.
"""

from dataclasses import dataclass

from app.agent.registry import Tool


@dataclass(frozen=True)
class Verdict:
    allowed: bool
    code: str | None = None  # why not, for the journal and the model
    detail: str | None = None
    approval: bool = False  # not run now: frozen and shown to the user to approve


ALLOW = Verdict(allowed=True)
WAITING_FOR_APPROVAL = "waiting_for_approval"
APPROVAL = Verdict(
    allowed=False,
    code=WAITING_FOR_APPROVAL,
    detail="Not done yet: this needs the user's approval. After your reply they get the "
    "exact action with Approve and Cancel buttons, and it runs only if they approve. Tell "
    "them briefly to approve it; do not repeat its details and do not say it is done.",
    approval=True,
)
NEEDS_APPROVAL = Verdict(
    allowed=False,
    code="needs_approval_unavailable",
    detail="This action needs the user's approval, which is not available here. "
    "Tell the user it cannot be done here.",
)
OUTSIDE_CONTENT_READ = Verdict(
    allowed=False,
    code="outside_content_read",
    detail="Not done: this turn has read web or email content, and after that this may "
    "not be done in the same turn. Tell the user what you found, and that you will do this if "
    "they ask again in their next message.",
)


def check(tool: Tool, *, tainted: bool = False, approvals: bool = False) -> Verdict:  # type: ignore[type-arg]
    """Whether a call of ``tool`` may run now; ``tainted``: the run has read outside
    content, or asked for it earlier in the same model turn; ``approvals``: the run
    can hand a call to the user to approve."""
    if tainted and tool.never_after_outside:  # e.g. a link to the vault's pages (Phase 7)
        return OUTSIDE_CONTENT_READ
    if tool.risk == "IRREVERSIBLE":
        return APPROVAL if approvals else NEEDS_APPROVAL
    if tainted and tool.risk == "WRITE":
        return APPROVAL if approvals else OUTSIDE_CONTENT_READ
    return ALLOW
