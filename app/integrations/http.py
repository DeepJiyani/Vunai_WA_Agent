"""The shared HTTP client: one per process, with timeouts that suit Meta's API."""

import httpx

# Connecting must be quick (a failure there means "not sent"); Meta's answer may take
# longer. Idle connections are dropped early: after the PC sleeps they are dead.
HTTP_TIMEOUT = httpx.Timeout(connect=5.0, read=30.0, write=30.0, pool=5.0)
HTTP_LIMITS = httpx.Limits(keepalive_expiry=5.0)


def new_http_client() -> httpx.AsyncClient:
    return httpx.AsyncClient(timeout=HTTP_TIMEOUT, limits=HTTP_LIMITS)
