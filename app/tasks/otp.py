"""One-time codes a task waits for (Phase 6).

A message that is only a code (4 to 8 digits) while a task of the user waits for one
answers it, in the transaction that saves the message: the stored message says
``[otp]``, so the code never reaches the history or the model. The code itself is sealed
in the vault (Phase 7), readable only by tool code, and deleted once the task's run has
had it, or after 10 minutes. A code that comes up to
10 minutes after the wait ended is hidden too, and the user is told it came too late.
"""

import re
from datetime import UTC, datetime, timedelta
from typing import Literal

from app.db.pool import Connection
from app.db.repos import tasks
from app.tasks import ops
from app.tasks.states import Budgets
from app.vault.service import Vault

REDACTED = "[otp]"
_CODE = re.compile(r"^\s*(\d{4,8})\s*$")
OTP_LATE_MINUTES = int(Budgets().otp_late.total_seconds() // 60)

Taken = Literal["used", "late"]


def code_in(text: str | None) -> str | None:
    match = _CODE.match(text or "")
    return match.group(1) if match else None


async def take_code(
    conn: Connection, user_id: int, text: str | None, vault: Vault | None
) -> Taken | None:
    """Inside the transaction that saves the message: give a code to the task that
    waits for it. Returns what became of it (None: the message is not such a code)."""
    code = code_in(text)
    if code is None:
        return None
    for asked in await tasks.waiting_inputs(conn, user_id):
        if asked.kind != "code":
            continue
        task = await tasks.get(conn, asked.task_id, lock=True)
        if task is None or task.finished or not await tasks.answer_input(conn, asked.id, REDACTED):
            continue
        if vault is not None:  # without a vault the code is not kept at all
            item = await vault.store(
                conn,
                user_id=user_id,
                kind="otp",
                label=f"code for task {task.id}",
                value=code.encode(),
                status="active",
                expires_at=datetime.now(UTC) + timedelta(minutes=OTP_LATE_MINUTES),
            )
            await tasks.set_input_item(conn, asked.id, item.id)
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


async def read_code(
    conn: Connection,
    vault: Vault,
    *,
    user_id: int,
    input_id: int,
    tool: str,
    run_id: int | None,
) -> str | None:
    """For tool code only (Phase 8 on): the code a task's question received, or None."""
    asked = await tasks.get_input(conn, input_id, user_id=user_id)
    if asked is None or asked.kind != "code" or asked.vault_item_id is None:
        return None
    value = await vault.read(
        conn, user_id=user_id, item_id=asked.vault_item_id, tool=tool, run_id=run_id
    )
    return value.decode()
