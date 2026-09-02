"""The controls in front of the two endpoints that have no login.

These are cheap to write and the only thing standing between an open,
per-request-billed endpoint and someone else's script, so they are tested
rather than trusted.
"""

from __future__ import annotations

import pytest
from fastapi import HTTPException

from app.core.ratelimit import Ceiling, SlidingWindow, client_key, limiter


class FakeRequest:
    """Enough of a Request for the limiter: a peer address and headers."""

    def __init__(self, host: str = "1.2.3.4", headers: dict[str, str] | None = None):
        self.headers = headers or {}
        self.client = type("Client", (), {"host": host})()


def test_each_client_gets_its_own_budget():
    window = SlidingWindow(limit=2, window=60.0)
    assert [window.allow("a"), window.allow("a"), window.allow("a")] == [
        True,
        True,
        False,
    ]
    # b is unaffected by a burning through its own allowance.
    assert window.allow("b") is True


def test_the_window_slides():
    window = SlidingWindow(limit=1, window=60.0)
    assert window.allow("a") is True
    assert window.allow("a") is False
    # Reach past the window rather than sleeping through it.
    window._hits["a"][0] -= 61
    assert window.allow("a") is True


def test_key_memory_is_bounded():
    """An unbounded key table turns the limiter into the leak it prevents."""
    window = SlidingWindow(limit=5, window=60.0, max_keys=10)
    for i in range(500):
        window.allow(f"client-{i}")
    assert len(window._hits) <= 10


def test_the_global_ceiling_ignores_who_is_asking():
    """The per-client limit assumes one abuser has one address. This does not."""
    ceiling = Ceiling(limit=3, window=3600.0)
    assert [ceiling.allow() for _ in range(4)] == [True, True, True, False]


def test_a_spoofed_forwarded_header_is_ignored_by_default():
    """Trusting `X-Forwarded-For` off a raw socket is not a weaker limit — it
    is no limit, because every request arrives in a brand new bucket."""
    spoofed = FakeRequest(host="9.9.9.9", headers={"x-forwarded-for": "6.6.6.6"})
    assert client_key(spoofed) == "9.9.9.9"


def test_the_forwarded_header_is_used_when_a_proxy_is_declared(monkeypatch):
    from app.core import ratelimit

    monkeypatch.setattr(ratelimit.settings, "trust_proxy_headers", True)
    request = FakeRequest(
        host="10.0.0.1", headers={"x-forwarded-for": "203.0.113.9, 10.0.0.1"}
    )
    assert client_key(request) == "203.0.113.9"


@pytest.mark.asyncio
async def test_one_client_cannot_drain_the_shared_ceiling():
    """The global check runs only for requests the per-client limit allowed, so
    a single abuser can spend the shared budget no faster than their own.

    ⚠️ `enforce` IS ASYNC NOW because the shared counter lives in Redis. The
    call sites are FastAPI dependencies, which await either kind — only these
    direct-call tests had to change.
    """
    window = SlidingWindow(limit=2, window=60.0)
    ceiling = Ceiling(limit=10, window=3600.0)
    enforce = limiter(window, "messages", ceiling)
    request = FakeRequest()

    await enforce(request)
    await enforce(request)
    with pytest.raises(HTTPException) as caught:
        await enforce(request)
    assert caught.value.status_code == 429
    # Two got through, so only two came out of the shared budget.
    assert ceiling.used == 2


@pytest.mark.asyncio
async def test_a_tripped_ceiling_refuses_everyone_including_a_fresh_client():
    window = SlidingWindow(limit=100, window=60.0)
    ceiling = Ceiling(limit=1, window=3600.0)
    enforce = limiter(window, "messages", ceiling)

    await enforce(FakeRequest(host="1.1.1.1"))
    with pytest.raises(HTTPException) as caught:
        await enforce(FakeRequest(host="2.2.2.2"))
    assert caught.value.status_code == 429
    assert "busy" in caught.value.detail
