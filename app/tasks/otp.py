"""One-time codes a task waits for (Phase 6).

A message that is only a code (4 to 8 digits) while a task of the user waits for one
answers it, in the transaction that saves the message: the stored message says
``[otp]``, so the code never reaches the history or the model. A code that comes up to
10 minutes after the wait ended is hidden too, and the user is told it came too late.
"""

import re
from typing import Literal

from app.db.pool import Connection
from app.db.repos import tasks
from app.tasks import ops
from app.tasks.states import Budgets

REDACTED = "[otp]"
_CODE = re.compile(r"^\s*(\d{4,8})\s*$")
OTP_LATE_MINUTES = int(Budgets().otp_late.total_seconds() // 60)

Taken = Literal["used", "late"]


def code_in(text: str | None) -> str | None:
    match = _CODE.match(text or "")
    return match.group(1) if match else None


async def take_code(conn: Connection, user_id: int, text: str | None) -> Taken | None:
    """Inside the transaction that saves the message: give a code to the task that
    waits for it. Returns what became of it (None: the message is not such a code)."""
    code = code_in(text)
    if code is None:
        return None
    for asked in await tasks.waiting_inputs(conn, user_id):
        if asked.kind != "code":
            continue
        task = await tasks.get(conn, asked.task_id, lock=True)
        if task is None or task.finished or not await tasks.answer_input(conn, asked.id, code):
            continue
        await ops.move(conn, task, "active")
        await ops.wake(
            conn,
            user_id,
            ops.INPUT_EVENT,
            task_id=task.id,
            dedupe_key=f"input-answered:{asked.id}",
            payload={"input_id": asked.id},
        )
        return "used"
    if await tasks.recently_closed_code(conn, user_id, minutes=OTP_LATE_MINUTES) is not None:
        return "late"
    return None
