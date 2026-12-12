"""Every table holding a user's data must be deleted with that user.

A table passes if it is ``users``, or it has a foreign key with
ON DELETE CASCADE to a table that passes (chains such as
task_steps -> tasks -> users are fine). Tables that hold no user data are
listed in ALLOWED_WITHOUT_USER, each with a reason.
"""

import asyncpg

ROOT_TABLE = "users"

ALLOWED_WITHOUT_USER: dict[str, str] = {
    "schema_migrations": "records which migrations ran; no user data",
    "llm_calls": "model-call counters and token usage, no content; user_id is set to NULL "
    "on delete so today's rate-limit counts stay correct",
    "service_heartbeats": "when each service process started and was last seen; no user data",
    "deleted_contacts": "keyed hashes of numbers whose owner asked for deletion; it must "
    "outlive the user so the number is not invited again by mistake, and holds no user data",
    "web_cache": "public web content keyed by an HMAC of the query or address; no query "
    "text and no user id, and rows expire within 24 hours",
    "search_usage": "searches sent to the provider per month; a counter, no user data",
    "site_policies": "what the browser may do on each website; no user data",
}

_TABLES = """
SELECT c.relname
FROM pg_class c
JOIN pg_namespace n ON n.oid = c.relnamespace
WHERE n.nspname = $1 AND c.relkind IN ('r', 'p') AND NOT c.relispartition
"""

_CASCADING_KEYS = """
SELECT child.relname AS child, parent.relname AS parent
FROM pg_constraint k
JOIN pg_class child ON child.oid = k.conrelid
JOIN pg_class parent ON parent.oid = k.confrelid
JOIN pg_namespace n ON n.oid = child.relnamespace
WHERE k.contype = 'f' AND k.confdeltype = 'c' AND n.nspname = $1
"""


async def tables_not_deleted_with_user(
    conn: asyncpg.Connection,
    schema: str,
    allowed: dict[str, str] | None = None,
) -> list[str]:
    """Tables in ``schema`` that would survive deleting their user's row."""
    allowed = ALLOWED_WITHOUT_USER if allowed is None else allowed
    tables = {row["relname"] for row in await conn.fetch(_TABLES, schema)}
    parents: dict[str, set[str]] = {}
    for row in await conn.fetch(_CASCADING_KEYS, schema):
        parents.setdefault(row["child"], set()).add(row["parent"])

    linked = {ROOT_TABLE} & tables
    changed = True
    while changed:
        changed = False
        for table in tables - linked:
            if parents.get(table, set()) & linked:
                linked.add(table)
                changed = True

    return sorted(tables - linked - set(allowed))
