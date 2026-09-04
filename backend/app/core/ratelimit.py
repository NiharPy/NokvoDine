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
from functools import lru_cache
from ipaddress import ip_address, ip_network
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

    @property
    def limit(self) -> int:
        return self._limit

    @property
    def window(self) -> float:
        return self._window

    def reset(self) -> None:
        """Forget every key. A test seam.

        ⚠️ NEEDED BECAUSE THE WINDOW IS PROCESS-GLOBAL AND TEST DATABASES ARE
        NOT. Each test gets a fresh in-memory database whose ids restart at 1,
        so a limiter keyed on a user id sees one test's attempts as the next
        test's — which shows up as an unrelated test failing with 429.
        """
        self._hits.clear()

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

    def reset(self) -> None:
        """Forget the window. The same test seam, for the same reason —
        see `SlidingWindow.reset`. A ceiling is process-global and shared by
        every test in a session, so without this the first suite to spend it
        makes every later one fail with 429."""
        self._hits.clear()

    @property
    def used(self) -> int:
        return len(self._hits)


@lru_cache(maxsize=1)
def _trusted_networks() -> tuple[ip_network, ...]:
    """The CIDRs whose forwarded headers are believed. Parsed once."""
    out = []
    for entry in settings.trusted_proxy_cidrs:
        try:
            out.append(ip_network(entry, strict=False))
        except ValueError:
            log.warning("ignoring unparseable trusted_proxy_cidr %r", entry)
    return tuple(out)


def _from_trusted_proxy(host: str) -> bool:
    try:
        address = ip_address(host)
    except ValueError:
        return False
    return any(address in net for net in _trusted_networks())


# --------------------------------------------------------------- shared state
#
# ⚠️ IN-MEMORY COUNTERS ARE PER WORKER, AND THE DEPLOYMENT RUNS TWO. That means
# the effective limit is double what is configured, the two workers never agree
# about who has spent what, and every deploy resets them — handing a sustained
# abuser a fresh allowance each time we ship. Redis gives one view of it.
#
# ⚠️ UNSET FALLS BACK TO MEMORY RATHER THAN REFUSING. A limiter that demanded a
# Redis server would make the offline test suite need one, and development too;
# the fallback is exactly the old behaviour, which is correct for one process.


class _RedisWindow:
    """A sliding window in a Redis sorted set, shared by every worker.

    One round trip per check: the pipeline drops timestamps outside the window,
    counts what remains, adds this hit and re-arms the TTL. Approximate at the
    edges under concurrency — two workers can both observe `limit - 1` and both
    admit — and that is the right trade here: the alternative is a Lua script or
    a lock on the busiest unauthenticated path in the product, to avoid letting
    one extra request through.
    """

    def __init__(self, client, limit: int, window: float, prefix: str) -> None:
        self._redis = client
        self._limit = limit
        self._window = window
        self._prefix = prefix

    async def allow(self, key: str) -> bool:
        import time as _time

        now = _time.time()
        name = f"rl:{self._prefix}:{key}"
        pipe = self._redis.pipeline()
        pipe.zremrangebyscore(name, 0, now - self._window)
        pipe.zcard(name)
        pipe.zadd(name, {f"{now}:{id(self)}": now})
        # ⚠️ THE EXPIRY IS WHAT STOPS THIS BEING A MEMORY LEAK IN REDIS. Every
        # distinct client IP creates a key; without a TTL they accumulate
        # forever, which is the unbounded growth `max_keys` guards against on
        # the in-memory path.
        pipe.expire(name, int(self._window) + 60)
        _, count, _, _ = await pipe.execute()
        return int(count) < self._limit


_client = None


def redis_client():
    """The shared connection, or None when unconfigured."""
    global _client
    if not settings.redis_url:
        return None
    if _client is None:
        import redis.asyncio as aioredis

        _client = aioredis.from_url(
            settings.redis_url, decode_responses=True,
            socket_timeout=0.25, socket_connect_timeout=0.25,
        )
    return _client


def reset_redis_client() -> None:
    """Test seam."""
    global _client
    _client = None


def client_key(request: Request) -> str:
    """Who to count against.

    ⚠️ THIS USED TO COLLAPSE EVERY CLIENT INTO ONE BUCKET, AND THAT MADE THE
    LIMITER AN AMPLIFIER RATHER THAN A DEFENCE. Behind a reverse proxy in
    Docker, `request.client.host` is the PROXY's container address — identical
    for every request on the platform. So the per-client window became a global
    one: a single abuser spent the whole allowance and every honest diner got
    429. The original comment anticipated "everyone behind one proxy shares a
    bucket" and judged it the right way round to be wrong. It was, on an ingress
    that overwrote the header for us. It stopped being acceptable the moment our
    own Caddy became the only thing in front.

    ⚠️ AND THE HEADER IS ONLY BELIEVED FROM A TRUSTED SOCKET. Trusting it from
    anywhere lets a caller name its own bucket per request, which is not a
    weaker limit but no limit at all — while looking exactly like a working one.
    Two conditions, both required:

        trust_proxy_headers   this deployment has a proxy that OVERWRITES
        trusted_proxy_cidrs   ...and this connection came from it

    An untrusted socket falls back to its own address rather than being
    rejected, because rejecting would break every direct local request.

    ⚠️ `CF-Connecting-IP` FIRST, AND WITHOUT IT CLOUDFLARE RE-CREATES THE BUG.
    The chain is client -> Cloudflare -> Caddy -> here. `X-Forwarded-For` is
    append-only, so its last hop is whatever the immediate peer was — which
    behind Cloudflare is a CLOUDFLARE EDGE ADDRESS, shared by thousands of
    unrelated visitors. Reading it would collapse them into a handful of buckets
    and reproduce exactly the failure this function was rewritten to fix, just
    with a bigger denominator. `CF-Connecting-IP` is set by Cloudflare and
    replaced on every request rather than appended to, so a client cannot forge
    one past the edge.

    ⚠️ AND `X-Forwarded-For` IS WALKED RIGHT-TO-LEFT, SKIPPING TRUSTED HOPS —
    not "the first entry" and not "the last". The header lists the original
    client leftmost with each proxy appending, so:

        the FIRST entry is what the client SENT, and is forgeable outright
        the LAST entry is our own proxy, identical for everybody

    Both are wrong, in opposite directions. The real client is the rightmost
    address that is NOT one of our proxies: walking in from the right passes
    over infrastructure we control and stops at the first hop we do not, which
    is the furthest point an attacker could have written. Anything they put to
    the left of it is skipped over rather than believed.
    """
    host = request.client.host if request.client else "unknown"

    if not (settings.trust_proxy_headers and _from_trusted_proxy(host)):
        return host

    # Cloudflare's, which names the real visitor. See above.
    cf = (request.headers.get("cf-connecting-ip") or "").strip()
    if cf:
        return cf

    hops = [
        part.strip()
        for part in (request.headers.get("x-forwarded-for") or "").split(",")
        if part.strip()
    ]
    for candidate in reversed(hops):
        if not _from_trusted_proxy(candidate):
            return candidate
    # Every hop was ours — a purely internal request. The socket is the truth.
    return host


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

    async def enforce(request: Request) -> None:
        key = client_key(request)

        if not await _allow(window, key, what):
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


async def allow(window: SlidingWindow, key: str, what: str) -> bool:
    """Public entry point for callers that supply their own key.

    ⚠️ EXISTS BECAUSE `limiter` KEYS ON THE CLIENT ADDRESS, AND SOMETIMES THAT
    IS THE WRONG THING TO COUNT. An MFA code guess attacks one ACCOUNT; the
    address it comes from is free to rotate, so budgeting per address would
    leave six digits effectively unlimited. Callers in that position key on the
    thing actually under attack and come through here.
    """
    return await _allow(window, key, what)


async def _allow(window: SlidingWindow, key: str, what: str) -> bool:
    """Ask Redis when it is configured, memory otherwise.

    ⚠️ A REDIS FAILURE ADMITS THE REQUEST RATHER THAN REFUSING IT, and that is
    deliberate. Redis is a rate limiter, not an authority: if it is unreachable
    the choice is between letting traffic through unlimited for the length of an
    outage, or turning a limiter outage into a total outage of ordering, sign-in
    and every diner conversation. The first is recoverable and the second is the
    incident.

    The in-memory window still runs underneath as a backstop, so a Redis outage
    degrades to per-worker limits — the old behaviour — rather than to none.
    """
    client = redis_client()
    if client is None:
        return window.allow(key)

    # The local window first: it is free, it needs no network, and it means a
    # Redis timeout is never on the path of an already-abusive client.
    if not window.allow(key):
        return False

    try:
        shared = _RedisWindow(client, window.limit, window.window, what)
        return await shared.allow(key)
    except Exception as exc:  # noqa: BLE001 — see the docstring
        log.warning("rate limit backend unavailable (%s); using local counts", exc)
        return True
