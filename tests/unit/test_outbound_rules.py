"""The send protocol's pure rules: what to do with a send in doubt, and retry waits."""

from datetime import UTC, datetime, timedelta

from app.db.repos.heartbeats import Heartbeat
from app.messaging.outbound import GiveUp, Retry, WaitUntil, decide_doubt, retry_wait

SENT = datetime(2026, 12, 14, 10, 0, tzinfo=UTC)
NOW = SENT + timedelta(minutes=2)


def api(started: datetime, seen: datetime = NOW) -> Heartbeat:
    return Heartbeat(started_at=started, seen_at=seen)


def decide(now: datetime = NOW, heartbeat: Heartbeat | None = None, retries: int = 0, newer=False):
    heartbeat = heartbeat or api(SENT - timedelta(hours=1), now)
    return decide_doubt(
        now=now,
        sending_at=SENT,
        api=heartbeat,
        doubtful_retries=retries,
        newer_reply_went_out=newer,
    )


def test_no_status_while_the_api_was_up_means_one_retry() -> None:
    assert decide() == Retry()


def test_a_second_doubt_is_given_up() -> None:
    assert decide(retries=1) == GiveUp()


def test_no_retry_once_a_newer_reply_went_out() -> None:
    assert decide(newer=True) == GiveUp()


def test_api_restarted_since_the_send_waits_for_meta_to_catch_up() -> None:
    restarted = SENT + timedelta(minutes=1)
    assert decide(heartbeat=api(restarted)) == WaitUntil(restarted + timedelta(minutes=15))
    later = restarted + timedelta(minutes=16)
    assert decide(now=later, heartbeat=api(restarted, later)) == Retry()


def test_api_down_waits_but_never_longer_than_an_hour() -> None:
    stale = api(SENT - timedelta(hours=1), seen=NOW - timedelta(minutes=5))
    assert decide(heartbeat=stale) == WaitUntil(NOW + timedelta(minutes=5))
    assert decide_doubt(
        now=NOW, sending_at=SENT, api=None, doubtful_retries=0, newer_reply_went_out=False
    ) == WaitUntil(NOW + timedelta(minutes=5))

    almost = SENT + timedelta(minutes=58)
    assert decide(now=almost, heartbeat=stale) == WaitUntil(SENT + timedelta(hours=1))
    after = SENT + timedelta(hours=1)
    assert decide(now=after, heartbeat=stale) == Retry()


def test_retry_waits_grow_and_stop_after_five_attempts() -> None:
    assert [retry_wait(n) for n in range(1, 6)] == [5.0, 15.0, 45.0, 135.0, None]


def test_clock_watch_reports_only_long_gaps() -> None:
    from app.worker.wakeup import ClockWatch

    times = iter([100.0, 101.0, 131.0, 500.0])
    watch = ClockWatch(max_gap=30, clock=lambda: next(times))
    assert watch.jumped() is None  # 1 s
    assert watch.jumped() is None  # exactly 30 s
    assert watch.jumped() == 369.0
