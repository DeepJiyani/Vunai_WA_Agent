"""What code allows a tool call to do (main plan, rules 4 and 5).

READ runs freely. WRITE runs and is reported. IRREVERSIBLE needs the user's approval
of the exact action; approvals arrive in Phase 6, so until then it is refused.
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


def check(tool: Tool) -> Verdict:  # type: ignore[type-arg]
    """Whether a call of ``tool`` may run now."""
    if tool.risk == "IRREVERSIBLE":
        return NEEDS_APPROVAL
    return ALLOW
