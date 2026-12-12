"""The task state machine: which status changes are legal, when a task may count as
done, and the budgets that end it. Code decides all of this, never the model.
"""

from dataclasses import dataclass
from datetime import timedelta
from typing import Any

from app.db.repos.tasks import Status, Step

# from -> the statuses it may move to
LEGAL: dict[Status, frozenset[Status]] = {
    "active": frozenset(
        {
            "waiting_user",
            "waiting_time",
            "waiting_approval",
            "waiting_browser",
            "done",
            "failed",
            "cancelled",
        }
    ),
    "waiting_user": frozenset({"active", "waiting_time", "failed", "cancelled"}),
    "waiting_time": frozenset({"active", "waiting_user", "failed", "cancelled"}),
    "waiting_approval": frozenset({"active", "failed", "cancelled"}),
    # A browser job runs for it; its result (or failure) wakes it (Phase 8).
    "waiting_browser": frozenset({"active", "failed", "cancelled"}),
    "done": frozenset(),
    "failed": frozenset(),
    "cancelled": frozenset(),
}


class IllegalChange(Exception):
    """A status change the state machine does not allow."""

    def __init__(self, old: Status, new: Status) -> None:
        super().__init__(f"a task cannot go from {old} to {new}")
        self.old = old
        self.new = new


def check_change(old: Status, new: Status) -> None:
    """Raises ``IllegalChange`` unless ``old -> new`` is legal (staying is always fine
    for a status that is not an end)."""
    if old == new and LEGAL[old]:
        return
    if new not in LEGAL[old]:
        raise IllegalChange(old, new)


@dataclass(frozen=True)
class Budgets:
    max_open: int = 3  # open tasks per user
    max_model_calls: int = 40  # per task, over all the runs that worked on it
    max_age: timedelta = timedelta(days=7)
    min_follow_up: timedelta = timedelta(minutes=15)
    progress_every: timedelta = timedelta(minutes=10)  # at most one progress message
    input_wait: timedelta = timedelta(days=2)  # a question waits this long at most
    otp_late: timedelta = timedelta(minutes=10)  # a late code is still hidden this long


def evidence_problem(evidence: list[Any], plan: list[Step]) -> str | None:
    """Why a task may not count as done yet; None if it may.

    It needs at least one item of evidence (a source with a figure and its date, a
    tool result, or the user's own answer), and every step done or skipped.
    """
    usable = [e for e in evidence if isinstance(e, str) and e.strip()]
    if not usable:
        return (
            "Not completed: give at least one piece of evidence (a source address with "
            "the figure and its date, or what the user answered)."
        )
    open_steps = [s.n for s in plan if s.status == "open"]
    if open_steps:
        numbers = ", ".join(str(n) for n in open_steps)
        return (
            f"Not completed: step(s) {numbers} are still open. Mark each done with "
            "step_done, or skip it with skip_step and a reason."
        )
    return None
