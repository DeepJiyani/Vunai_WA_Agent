"""Connection pool (D10) and the test-database guard (D11)."""

import pytest

from app.db.pool import create_pool
from tests.db.conftest import require_test_database


async def test_pool_connects_and_round_trips_jsonb(test_dsn: str) -> None:
    pool = await create_pool(test_dsn, app_name="wa_agent_tests", max_size=2)
    try:
        async with pool.acquire() as conn:
            assert await conn.fetchval("SELECT 1") == 1
            value = {"text": "નમસ્તે", "items": [1, 2], "ok": True}
            assert await conn.fetchval("SELECT $1::jsonb", value) == value
            assert await conn.fetchval("SHOW timezone") == "UTC"
            assert await conn.fetchval("SELECT current_setting('application_name')") == (
                "wa_agent_tests"
            )
    finally:
        await pool.close()
    assert pool.is_closing()


@pytest.mark.parametrize(
    "dsn",
    [
        "",
        "postgresql://u:p@127.0.0.1:5432/wa_agent",
        "postgresql://u:p@127.0.0.1:5432/wa_agent_test_copy",
    ],
)
def test_guard_refuses_non_test_databases(dsn: str) -> None:
    with pytest.raises(RuntimeError):
        require_test_database(dsn)


def test_guard_accepts_test_database() -> None:
    dsn = "postgresql://u:p@127.0.0.1:5432/wa_agent_test"
    assert require_test_database(dsn) == dsn
