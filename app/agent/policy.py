"""What code allows a tool call to do (main plan, rules 4 and 5).

READ runs freely. WRITE runs and is reported. IRREVERSIBLE needs the user's approval
of the exact action; approvals arrive in Phase 6, so until then it is refused.

The taint rule (Phase 5): once a run has read outside content (a web search or a
page), text written by strangers has been in front of the model, so the run may no
longer change anything. Every WRITE is refused; the user can ask for it again in their
next message, whose run starts clean. Phase 6 turns the refusal into an approval.
"""

from dataclasses import dataclass

from app.agent.registry import Tool


@dataclass(frozen=True)
class Verdict:
    allowed: bool
    code: str | None = None  # why not, for the journal and the model
    detail: str | None = None


ALLOW = Verdict(allowed=True)
NEEDS_APPROVAL = Verdict(
    allowed=False,
    code="needs_approval_unavailable",
    detail="This action needs the user's approval, which is not available yet. "
    "Tell the user it cannot be done here.",
)
OUTSIDE_CONTENT_READ = Verdict(
    allowed=False,
    code="outside_content_read",
    detail="Not done: this turn has read web content, and after that no change may be "
    "made in the same turn. Tell the user what you found, and that you will do this if "
    "they ask again in their next message.",
)


def check(tool: Tool, *, tainted: bool = False) -> Verdict:  # type: ignore[type-arg]
    """Whether a call of ``tool`` may run now; ``tainted``: the run has read outside
    content, or asked for it earlier in the same model turn."""
    if tool.risk == "IRREVERSIBLE":
        return NEEDS_APPROVAL
    if tainted and tool.risk != "READ":
        return OUTSIDE_CONTENT_READ
    return ALLOW
