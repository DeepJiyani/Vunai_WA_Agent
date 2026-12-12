"""Job handlers: daily housekeeping, the occurrences of reminders, and the follow-ups
and expiries of tasks and approvals."""

import functools

import asyncpg

from app.agent import approvals as approval_flow
from app.core.exceptions import AppException
from app.core.logging import get_logger
from app.db.pool import Connection
from app.db.repos import (
    agent_runs,
    browser,
    events,
    jobs,
    llm_calls,
    messages,
    outbound,
    reminders,
    tasks,
    vault,
    web,
)
from app.db.repos.jobs import Job
from app.integrations.throttle import DailyQuotaExhausted
from app.memory.embedder import Embedder, embed_missing
from app.reminders.firing import (
    ANSWER_JOB,
    REMINDER_JOB,
    FiringRules,
    answer_job,
    reminder_job,
)
from app.scheduler.jobs_loop import Finish, Handler
from app.tasks import ops as task_ops
from app.tasks.jobs import approval_expire_job, task_expire_job, task_wake_job
from app.vault import confirm as vault_confirm

logger = get_logger("scheduler.handlers")

HOUSEKEEPING = "housekeeping"
DAY_SECONDS = 24 * 60 * 60
ABANDONED_AFTER_MINUTES = 10  # a model call still "reserved" after this died with its process
KEEP_LLM_CALLS_DAYS = 30


async def schedule_housekeeping(conn: Connection, *, in_seconds: float = 0) -> None:
    """Make sure one housekeeping job is waiting (a no-op if there is one already)."""
    await jobs.schedule(conn, kind=HOUSEKEEPING, in_seconds=in_seconds, dedupe_key=HOUSEKEEPING)


async def housekeeping(
    pool: asyncpg.Pool,
    job: Job,
    *,
    embedder: Embedder,
    retention_days: int,
    stopped_keep_days: int = 30,
) -> Finish:
    """Tidy the model-call records, delete what is older than the retention time,
    embed the facts that have no vector of the current model, then schedule
    tomorrow's run.

    Summaries and facts are not touched: they stay until the user deletes them.
    """
    async with pool.acquire() as conn:
        abandoned = await llm_calls.mark_abandoned(conn, older_than_minutes=ABANDONED_AFTER_MINUTES)
        deleted = await llm_calls.delete_older_than(conn, days=KEEP_LLM_CALLS_DAYS)
    logger.info(
        "Housekeeping: %s model calls marked abandoned, %s old records deleted",
        abandoned,
        deleted,
    )
    async with pool.acquire() as conn:
        old_messages = await messages.delete_older_than(conn, days=retention_days)
        old_texts = await outbound.delete_older_than(conn, days=retention_days)
        old_events = await events.delete_handled_older_than(conn, days=retention_days)
        old_runs = await agent_runs.delete_finished_older_than(conn, days=retention_days)
        old_reminders = await reminders.delete_closed(
            conn, stopped_days=stopped_keep_days, closed_days=retention_days
        )
        old_web = await web.delete_expired(conn)
        old_tasks = await tasks.delete_finished_older_than(conn, days=retention_days)
        old_secrets = await vault.delete_expired(conn)
        old_reads = await vault.delete_old_reads(conn, days=retention_days)
        old_links = await conn.execute(
            "DELETE FROM one_time_links WHERE expires_at < now() - interval '1 day'"
        )
        old_browsing = await browser.delete_old(conn, days=retention_days)
    logger.info(
        "Housekeeping: older than %s days and deleted: %s messages, "
        "%s fixed texts, %s inbox entries without a message, %s agent runs, %s reminders "
        "(stopped ones after %s days); %s expired web cache rows; %s finished tasks; "
        "%s unconfirmed or used secrets, %s secret-read records, %s old links, "
        "%s browser runs",
        retention_days,
        old_messages,
        old_texts,
        old_events,
        old_runs,
        old_reminders,
        stopped_keep_days,
        old_web,
        old_tasks,
        old_secrets,
        old_reads,
        old_links.split()[-1],
        old_browsing,
    )
    try:
        embedded = await embed_missing(pool, embedder)
    except (AppException, DailyQuotaExhausted) as exc:  # tomorrow's run tries again
        logger.warning("Housekeeping: facts could not be embedded (%s)", type(exc).__name__)
    else:
        if embedded:
            logger.info("Housekeeping: %s facts embedded", embedded)

    async def schedule_next(conn: Connection) -> None:
        await schedule_housekeeping(conn, in_seconds=DAY_SECONDS)

    return schedule_next


def handlers(
    embedder: Embedder,
    *,
    retention_days: int,
    firing: FiringRules | None = None,
    stopped_keep_days: int = 30,
) -> dict[str, Handler]:
    """The handler of every job kind, with what it needs."""
    return {
        HOUSEKEEPING: functools.partial(
            housekeeping,
            embedder=embedder,
            retention_days=retention_days,
            stopped_keep_days=stopped_keep_days,
        ),
        REMINDER_JOB: functools.partial(reminder_job, rules=firing or FiringRules()),
        ANSWER_JOB: answer_job,
        task_ops.WAKE_JOB: task_wake_job,
        task_ops.EXPIRE_JOB: task_expire_job,
        task_ops.APPROVAL_EXPIRE_JOB: approval_expire_job,
        approval_flow.CHECK_JOB: approval_flow.check_job,
        vault_confirm.EXPIRE_JOB: vault_confirm.expire_job,
    }
