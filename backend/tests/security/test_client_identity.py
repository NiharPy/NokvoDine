"""Who a rate limit is counted against.

⚠️ THE BUG THIS PINS MADE THE LIMITER AN AMPLIFIER. Behind a reverse proxy in
Docker, `request.client.host` is the PROXY's container address — identical for
every request on the platform. So the per-client window was really a global one:
one abuser spent the whole allowance and every honest diner got 429. A limiter
that lets one person deny service to everyone is worse than none, because it
looks like a control.

Every test here needs TWO clients to mean anything. A single-client fixture
would pass against the broken version.
"""

from __future__ import annotations

import pytest

from app.core.config import settings
from app.core.ratelimit import SlidingWindow, client_key, limiter


class FakeRequest:
    def __init__(self, host="1.2.3.4", headers=None):
        self.client = type("C", (), {"host": host})()
        self.headers = headers or {}


@pytest.fixture
def behind_proxy(monkeypatch):
    """The deployment's shape: Caddy on a private address, trusted."""
    monkeypatch.setattr(settings, "trust_proxy_headers", True)
    from app.core import ratelimit

    ratelimit._trusted_networks.cache_clear()  # noqa: SLF001
    yield
    ratelimit._trusted_networks.cache_clear()  # noqa: SLF001


# ---------------------------------------------------- two clients, two buckets


def test_two_diners_behind_the_proxy_are_two_clients(behind_proxy):
    """⚠️ THE ONE. Before the fix both of these returned the proxy's address."""
    one = FakeRequest(host="172.18.0.5", headers={"x-forwarded-for": "203.0.113.1"})
    two = FakeRequest(host="172.18.0.5", headers={"x-forwarded-for": "203.0.113.2"})

    assert client_key(one) != client_key(two)
    assert client_key(one) == "203.0.113.1"


@pytest.mark.asyncio
async def test_one_abuser_cannot_429_everybody_else(behind_proxy):
    """The whole point, at the level a diner would feel it."""
    window = SlidingWindow(limit=2, window=60.0)
    enforce = limiter(window, "searches")

    abuser = FakeRequest(host="172.18.0.5", headers={"x-forwarded-for": "203.0.113.1"})
    innocent = FakeRequest(host="172.18.0.5", headers={"x-forwarded-for": "203.0.113.2"})

    await enforce(abuser)
    await enforce(abuser)
    with pytest.raises(Exception):
        await enforce(abuser)  # they have spent their own allowance

    await enforce(innocent)  # ...and must not have spent anyone else's


def test_cloudflares_header_wins_over_the_forwarded_chain(behind_proxy):
    """⚠️ WITHOUT THIS, CLOUDFLARE RE-CREATES THE BUG WITH A BIGGER
    DENOMINATOR. `X-Forwarded-For`'s last hop behind Cloudflare is a CLOUDFLARE
    EDGE address shared by thousands of unrelated visitors — so reading it would
    collapse them into a handful of buckets. `CF-Connecting-IP` names the real
    visitor and is replaced by Cloudflare rather than appended to."""
    request = FakeRequest(
        host="172.18.0.5",
        headers={
            "cf-connecting-ip": "203.0.113.7",
            "x-forwarded-for": "203.0.113.7, 172.71.0.9",
        },
    )

    assert client_key(request) == "203.0.113.7"


# ------------------------------------------------------------ what is refused


def test_a_spoofed_header_from_an_untrusted_socket_is_ignored():
    """⚠️ THE FIX MUST NOT BE WORSE THAN THE BUG. Believing the header from any
    socket lets a caller name a fresh bucket per request — not a weaker limit
    but none at all, while looking exactly like a working one."""
    spoofed = FakeRequest(host="9.9.9.9", headers={"x-forwarded-for": "6.6.6.6"})

    assert client_key(spoofed) == "9.9.9.9"


def test_a_client_supplied_prefix_cannot_shift_the_bucket(behind_proxy):
    """⚠️ THE CLASSIC SPOOF, WHICH THE OLD CODE WAS VULNERABLE TO. A client may
    send its own `X-Forwarded-For` and the proxy APPENDS to it, so the leftmost
    entry is attacker-controlled. Reading it — which is what the previous
    implementation did — hands every request a bucket of its own choosing."""
    forged = FakeRequest(
        host="172.18.0.5",
        headers={"x-forwarded-for": "1.1.1.1, 203.0.113.4"},
    )

    # The rightmost untrusted hop is what our proxy observed.
    assert client_key(forged) == "203.0.113.4"


def test_internal_traffic_falls_back_to_the_socket(behind_proxy):
    """Every hop ours means there is no external client to name."""
    internal = FakeRequest(
        host="172.18.0.5", headers={"x-forwarded-for": "172.18.0.9"}
    )

    assert client_key(internal) == "172.18.0.5"


def test_a_missing_header_is_not_an_error(behind_proxy):
    assert client_key(FakeRequest(host="172.18.0.5")) == "172.18.0.5"
