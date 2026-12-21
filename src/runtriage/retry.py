"""One retry policy for every outbound HTTP call (model providers, orchestrators, trackers).

Transient failures (timeouts, connection errors, 429 and 5xx) are retried a few times with
a growing pause, honouring a `Retry-After` header up to a cap. Anything else, and the last
failed attempt, comes back unchanged for the caller's own error handling.
"""
from __future__ import annotations

import time
from typing import Any

import httpx

RETRY_STATUS = {429, 500, 502, 503, 504}
ATTEMPTS = 3
MAX_WAIT = 30.0  # seconds; a server asking for longer is not waited for


def _wait(response: httpx.Response | None, attempt: int) -> float:
    if response is not None:
        try:
            return min(max(float(response.headers.get("retry-after", "")), 0.0), MAX_WAIT)
        except ValueError:
            pass
    return min(2.0 ** attempt, MAX_WAIT)  # 1s, 2s, ...


def send(client: Any, method: str, url: str, **kwargs: Any) -> httpx.Response:
    """`client.<method>(url, **kwargs)`, retried on transient failures. Does not raise for HTTP status."""
    for attempt in range(ATTEMPTS):
        last = attempt == ATTEMPTS - 1
        try:
            response = getattr(client, method)(url, **kwargs)
        except (httpx.TimeoutException, httpx.NetworkError, httpx.RemoteProtocolError):
            if last:
                raise
            time.sleep(_wait(None, attempt))
            continue
        if response.status_code not in RETRY_STATUS or last:
            return response
        time.sleep(_wait(response, attempt))
    raise AssertionError("unreachable")  # pragma: no cover
