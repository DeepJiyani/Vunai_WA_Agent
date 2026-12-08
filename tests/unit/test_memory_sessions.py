"""The 45-minute rule (U4), and when a session is worth a summary."""

from datetime import UTC, datetime, timedelta

from app.memory.sessions import starts_new_session
from app.worker.session_work import worth_learning

GAP = timedelta(minutes=45)
LAST = datetime(2026, 12, 10, 9, 0, tzinfo=UTC)


def test_a_message_within_the_gap_stays_in_the_session() -> None:
    assert not starts_new_session(LAST + timedelta(minutes=44), LAST, GAP)
    assert not starts_new_session(LAST + GAP, LAST, GAP)  # exactly 45 minutes still joins


def test_a_message_after_the_gap_starts_a_new_session() -> None:
    assert starts_new_session(LAST + timedelta(minutes=46), LAST, GAP)


def test_the_first_message_ever_starts_a_session() -> None:
    assert starts_new_session(LAST, None, GAP)


def test_a_message_that_arrives_out_of_order_stays_in_the_session() -> None:
    assert not starts_new_session(LAST - timedelta(minutes=3), LAST, GAP)
    assert not starts_new_session(LAST - timedelta(hours=3), LAST, GAP)


def test_a_few_short_words_are_not_worth_a_summary() -> None:
    assert not worth_learning([])
    assert not worth_learning(["ok", "hi", "👍", "hmm", "12345 67890 12345 67890"])
    assert worth_learning(["ok", "મારી બહેન રાજકોટમાં રહે છે"])
    assert worth_learning(["kal exam", "che ane", "tension"])  # letters add up over messages
