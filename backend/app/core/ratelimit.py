"""A per-client request ceiling for the endpoints that have no login in front.

WHY THIS EXISTS. `/api/chat` and `/api/discovery/search` are public — a diner
arriving at `/dine` has not signed in and must not have to. Authentication was
never the thing protecting them from abuse anyway (README §29), but `/api/chat`
spends real money on every call: README §2's third trap records that the
classifier prompt alone is ~6,760 tokens and is most of the bill. An open
endpoint that bills per request needs a floor under it.

TWO CONTROLS, BECAUSE THEY FAIL DIFFERENTLY.

`SlidingWindow` counts per client, and it assumes an abuser has one address.
That assumption is wrong for anyone using a botnet, a proxy pool, or a phone on
mobile data, so on its own it stops carelessness and nothing else.

`Ceiling` counts everyone together. It cannot tell who is doing what and does
not try: past N requests an hour the endpoint stops answering, whoever is
asking. That makes it the only control here that bounds the bill regardless of
how the traffic is spread — and the one that can also refuse honest diners, so
it is set from a budget rather than from a guess about usage. A tripped ceiling
is an incident: it is logged at WARNING with the count, because the alternative
is discovering it from an invoice.

WHAT THIS IS NOT. It is in-process and in-memory, so each replica counts
separately and a restart forgets everything — with N replicas the real ceiling
is N × the configured one. Real rate limiting belongs at the ingress, where it
sees every replica at once and rejects before a worker is occupied. This is
what fits in the application, and the difference matters enough to say plainly
rather than to imply by calling the module `ratelimit`.
"""

from __future__ import annotations

import logging
import time
from collections import OrderedDict, deque
from collections.abc import Callable

from fastapi import HTTPException, Request, status

from app.core.config import settings

log = logging.getLogger("nokvo.ratelimit")


class SlidingWindow:
    """Allow at most `limit` hits per `window` seconds, per key."""

    def __init__(self, limit: int, window: float = 60.0, max_keys: int = 8192) -> None:
        self._limit = limit
        self._window = window
        self._max_keys = max_keys
        # Ordered so the least recently seen key is the one evicted. Without a
        # bound, every unique client IP is remembered forever and the limiter
        # becomes the memory leak it was added to prevent.
        self._hits: OrderedDict[str, deque[float]] = OrderedDict()

    def allow(self, key: str) -> bool:
        now = time.monotonic()
        window = self._hits.setdefault(key, deque())
        self._hits.move_to_end(key)

        while window and now - window[0] > self._window:
            window.popleft()

        if len(window) >= self._limit:
            return False

        window.append(now)

        while len(self._hits) > self._max_keys:
            self._hits.popitem(last=False)
        return True


class Ceiling:
    """At most `limit` requests per `window`, across every client at once."""

    def __init__(self, limit: int, window: float = 3600.0) -> None:
        self._limit = limit
        self._window = window
        self._hits: deque[float] = deque()

    def allow(self) -> bool:
        now = time.monotonic()
        while self._hits and now - self._hits[0] > self._window:
            self._hits.popleft()
        if len(self._hits) >= self._limit:
            return False
        self._hits.append(now)
        return True

    @property
    def used(self) -> int:
        return len(self._hits)


def client_key(request: Request) -> str:
    """Who to count against.

    `X-Forwarded-For`'s first entry is the original client — but ONLY where
    something in front overwrites the header rather than appending to whatever
    the client sent. `settings.trust_proxy_headers` gates it for that reason,
    and defaults to off: reading a spoofable header from an untrusted socket
    hands every request its own bucket, which is not a weaker limit but no
    limit at all, while looking exactly like a working one.
    """
    if settings.trust_proxy_headers:
        forwarded = request.headers.get("x-forwarded-for")
        if forwarded:
            return forwarded.split(",")[0].strip()
    return request.client.host if request.client else "unknown"


def limiter(
    window: SlidingWindow, what: str, ceiling: Ceiling | None = None
) -> Callable[[Request], None]:
    """A FastAPI dependency that 429s past the ceiling.

    A dependency rather than a call inside the handler, so the handler keeps a
    signature made only of the things it actually answers with. That is not
    tidiness: `tests/discovery/` calls `search()` directly precisely because
    its inputs are its inputs, and threading a `Request` through for a
    cross-cutting concern would have made every one of those tests construct a
    fake HTTP request to test a database query.
    """

    def enforce(request: Request) -> None:
        key = client_key(request)

        if not window.allow(key):
            # Logged at INFO, not WARNING: one client hitting its own limit is
            # the control working, not an incident.
            log.info("rate limited: %s exceeded the %s limit", key, what)
            raise HTTPException(
                status.HTTP_429_TOO_MANY_REQUESTS,
                f"Too many {what} in a short time. Give it a minute and try again.",
            )

        # The global check runs SECOND and only for requests the per-client
        # limit already allowed, so one abuser cannot spend the shared budget
        # faster than their own ceiling lets them.
        if ceiling is not None and not ceiling.allow():
            log.warning(
                "GLOBAL CEILING TRIPPED for %s at %d in the window; "
                "last client %s. The endpoint is now refusing everyone.",
                what,
                ceiling.used,
                key,
            )
            raise HTTPException(
                status.HTTP_429_TOO_MANY_REQUESTS,
                "The assistant is unusually busy right now. Please try again shortly.",
            )

    return enforce
