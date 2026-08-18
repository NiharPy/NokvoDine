"""The router must not know the cart exists.

`tests/test_dispatcher.py` already asserts that no module under `app/router/`
imports `app.chat`. This adds the same guarantee for `app.cart`, and it is the
structural reason the reconciliation work in `app/cart/reconcile.py` cannot
change the 1,500-case router benchmark: the classifier has no dependency on,
and no awareness of, anything the cart layer does.

Dependencies point one way — cart imports router, never the reverse. If that
ever inverts, a cart change can silently move routing behaviour, and the only
honest response would be to re-benchmark the router on every cart commit.
"""

from __future__ import annotations

from pathlib import Path

ROUTER = Path(__file__).resolve().parents[1] / "app" / "router"


def test_router_does_not_import_the_cart_layer():
    offenders = [
        path.name
        for path in ROUTER.rglob("*.py")
        if "app.cart" in path.read_text()
    ]
    assert not offenders, f"router modules importing app.cart: {offenders}"


def test_router_does_not_import_the_chat_layer():
    """Mirrors the assertion in test_dispatcher.py, kept beside its sibling."""
    offenders = [
        path.name
        for path in ROUTER.rglob("*.py")
        if "app.chat" in path.read_text()
    ]
    assert not offenders, f"router modules importing app.chat: {offenders}"
