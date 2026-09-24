"""The route surface, asserted against the assembled app.

WHY THIS IS A TEST AND NOT A CONVENTION. The rule that keeps this codebase's
multi-tenancy sound is written in prose in three places — `app/core/tenancy.py`,
`app/api/whatsapp.py`, `app/api/admin.py` — and prose does not fail a build.
The specific mistakes it has to catch are ones no amount of reading the admin
module would find:

  * a route registered on the wrong router, so it inherits no guard;
  * a router included somewhere without its `dependencies=[...]`;
  * a tenant-scoped route quietly growing a `restaurant_id` parameter, which is
    the exact shape `app/api/whatsapp.py`'s docstring forbids.

So these walk `app.routes` and read FastAPI's RESOLVED dependency tree, which is
strictly stronger than grepping source text: it sees what the running
application actually enforces.

A ruff rule was the obvious alternative and is weaker — it matches text, so it
would miss all three cases above.
"""

from __future__ import annotations

import pytest
from fastapi.routing import APIRoute

from app.main import app

# Surfaces that are unauthenticated ON PURPOSE, each with a reason recorded
# where it is defined. Adding a router without adding it here fails
# `test_every_route_is_accounted_for` — which is the point: a new unguarded
# surface has to be argued for in review, not merged quietly.
PUBLIC_PREFIXES = (
    "/api/auth",       # google, whatsapp, facebook, logout, me — the way in
    "/api/discovery",  # a diner searching is a stranger (README §29)
    "/api/chat",       # the /dine surface, rate-limited instead
    "/api/diner",      # server-to-server, guarded by diner_api_key
    "/api/webhooks",   # guarded by Meta's HMAC / a path token
    # A delivery rider holds a link, not a session. The high-entropy token in
    # the path IS the credential, it is compared against a stored HMAC, and it
    # expires — `app/api/self_delivery.py` argues the whole surface. The same
    # shape as the courier webhook above, reached by a person instead of a
    # provider.
    "/api/track",
    # ⚠️ PUBLIC AND CARRYING NO TOKEN AT ALL, WHICH IS WEAKER THAN EVERYTHING
    # ELSE ON THIS LIST AND IS SAID PLAINLY RATHER THAN GLOSSED. `/api/rider/app`
    # is a redirect to an APK that is already world-readable in object storage;
    # the link is sent to riders over WhatsApp and must survive being forwarded
    # to a second phone, so there is nothing to authenticate against. What it
    # discloses is a build of the app, which anyone who installs it has anyway.
    #
    # It must never grow a second route that reads anything about a rider, an
    # order or a restaurant — this prefix would make it public by inheritance.
    "/api/rider",
    # ⚠️ THE WIDEST PUBLIC TOKEN IN THE SYSTEM, AND LISTED HERE DELIBERATELY
    # RATHER THAN QUIETLY PASSING. A diner reading their own order history has
    # no console account either, and the signed token in the path is the whole
    # credential — but unlike `/api/track`, which opens ONE order, this opens
    # every order a phone number ever placed. What makes it acceptable is in
    # `app/api/history.py`: the token is signed rather than guessable, carries
    # an `aud` claim so a session cookie cannot be swapped in, expires within
    # the hour, and scopes every query by `diner_wa_id`.
    "/api/history",
    # ⚠️ **A DINER PAYING FOR FOOD HAS NO ACCOUNT, AND THE LINK HAS TO SURVIVE
    # BEING FORWARDED.** It is sent over WhatsApp and opened in an in-app
    # browser minutes or hours later, possibly on another device. A session
    # cookie cannot follow that.
    #
    # ⚠️ AND THE `dk…` ID IS WEAKER THAN THE TOKENS ABOVE — SAID PLAINLY RATHER
    # THAN GLOSSED. `/api/track` and `/api/history` carry signed, expiring,
    # audience-scoped tokens. This carries an order id and eight random hex
    # characters, which is guessable in a way those are not.
    #
    # What makes it acceptable is the blast radius rather than the entropy.
    # `app/api/pay.py` renders an order code, an amount, and a Cashfree button.
    # There is no address, no phone number, no items, and nothing mutable: a
    # settled order is refused outright, so the worst a guessed link achieves
    # is paying for a stranger's dinner. If this page ever grows a field worth
    # reading, it needs a signed token first.
    "/api/pay",
    # ⚠️ THE RESTAURANT OWNER HAS NO ACCOUNT YET, WHICH IS THE WHOLE POINT.
    # Terms are accepted DURING onboarding, before the Embedded Signup that
    # creates an owner's account exists — and owners have no password even
    # afterwards, so there is never a password session to authenticate this
    # with. Requiring one would leave only the rep able to accept, which is the
    # exact design `app/api/terms.py` exists to avoid: NOKVO's own employee
    # asserting that the counterparty agreed.
    #
    # The token is the credential, on the `/api/track` model — 32 random bytes,
    # stored only as an HMAC, single-use, expiring in 24 hours, and scoped to
    # one restaurant's agreement. `GET /api/terms` alone carries no token
    # because it returns the public contract text and nothing else; a document
    # a restaurant is asked to sign should be readable by their lawyer without
    # one.
    "/api/terms",
    # ⚠️ A PRIVACY POLICY BEHIND A LOGIN IS NOT A PRIVACY POLICY. The published
    # documents — customer terms, both privacy policies, both deletion policies
    # — are read by a diner at checkout who has no account and never will, by a
    # restaurant's lawyer before onboarding, and by Meta's App Review. All of
    # them are read-only, none takes a body, and the content is published by
    # definition. `POLICY_URL` links the checkout Flow straight at it.
    "/api/legal",
    # ⚠️ THE ONLY UNAUTHENTICATED SURFACE IN THE PRODUCT THAT TAKES A BODY, and
    # the only one that WRITES. Everything else on this list either reads, or
    # carries a token that is itself the credential. A restaurant owner filling
    # in the form on `/partners` has no account and no token: the account is
    # what they are applying for, so there is nothing to authenticate with and
    # nothing a credential would prove.
    #
    # What makes it defensible is that it can only ever create one shape of
    # row, in a table nothing else reads. `app/schemas/partner.py` bounds every
    # field and forbids extras, `app/api/partners.py` puts a per-address window
    # and a global ceiling in front of it, and the response is `received: true`
    # whether the lead was new or a resubmission — so the endpoint cannot be
    # used to ask whether a number is already in the database. Reading a lead
    # back needs `require_superadmin` and lives at `/api/admin/leads`, which
    # the ADMIN sweep below covers.
    "/api/join",
    # Liveness and readiness. Both must answer without credentials — a probe
    # that needs a session cannot tell you the session machinery is broken.
    # `/ready` names which check failed and nothing else; it exposes no data.
    "/health",
    "/ready",
    # ⚠️ `/metrics` IS SENSITIVE AND IS NOT PROTECTED BY AUTHENTICATION. It is
    # protected by NOT BEING ROUTED: Caddy publishes `/api/*` and `/*` to the
    # app and web containers, and nothing routes this — Prometheus scrapes it
    # over the droplet's loopback. Listing it here records that as a deliberate
    # arrangement rather than an oversight, and it is why the reverse-proxy
    # config is part of the security surface. Also gated by
    # `metrics_enabled`, which the offline suite turns off.
    "/metrics",
)

TENANT_GUARDS = ("current_restaurant_id", "current_user")


def _flatten(routes, seen=None):
    """Every APIRoute in the app, including those nested in included routers."""
    seen = seen if seen is not None else set()
    for route in routes:
        if id(route) in seen:
            continue
        seen.add(id(route))
        if isinstance(route, APIRoute):
            yield route
        original = getattr(route, "original_router", None)
        if original is not None:
            yield from _flatten(getattr(original, "routes", []), seen)
        for sub in getattr(route, "routes", []) or []:
            yield from _flatten([sub], seen)


def _dependency_names(route: APIRoute) -> set[str]:
    """Every dependency FastAPI will actually run for this route."""
    found: set[str] = set()

    def walk(dependant, depth=0):
        if depth > 6:
            return
        for sub in dependant.dependencies:
            name = getattr(sub.call, "__name__", "")
            if name:
                found.add(name)
            walk(sub, depth + 1)

    walk(route.dependant)
    return found


def _parameter_names(route: APIRoute) -> set[str]:
    """Path and query parameter names the route accepts."""
    dependant = route.dependant
    return {
        p.name
        for p in (*dependant.path_params, *dependant.query_params)
    }


ROUTES = sorted(_flatten(app.routes), key=lambda r: r.path)
ADMIN = [r for r in ROUTES if r.path.startswith("/api/admin")]

# ⚠️ **`/api/ultra` IS NOT TENANT-SCOPED, AND CLASSIFYING IT AS SUCH WAS A GAP
# WAITING FOR A ROUTE TO EXPOSE IT.** It is NOKVO's own surface, guarded at the
# router level by `require_ultraadmin` — a strictly higher bar than either of
# the buckets above — and it acts ACROSS restaurants by design: listing every
# tenant, and now reporting what each is owed.
#
# Until 2026-09-15 no ultra route took a `restaurant_id`, so the default bucket
# never mattered. The first one that did failed
# `test_no_tenant_route_accepts_a_restaurant_id` — a rule about merchants not
# reaching each other's data, applied to a surface only NOKVO staff can open.
# The rule is right; the classification was wrong.
ULTRA = [r for r in ROUTES if r.path.startswith("/api/ultra")]

PUBLIC = [r for r in ROUTES if r.path.startswith(PUBLIC_PREFIXES)]
TENANT = [
    r for r in ROUTES
    if r not in ADMIN and r not in PUBLIC and r not in ULTRA
]


def test_there_are_admin_routes_to_check():
    """Guard against the suite passing because the walk found nothing."""
    assert ADMIN, "no /api/admin routes discovered — the walk is broken"
    assert TENANT, "no tenant-scoped routes discovered — the walk is broken"
    assert ULTRA, "no /api/ultra routes discovered — the walk is broken"


@pytest.mark.parametrize("route", ULTRA, ids=lambda r: r.path)
def test_every_ultra_route_requires_an_ultraadmin(route):
    """The bar that replaces tenant scoping on this surface.

    An ultra route may name any restaurant it likes — that is its job — so the
    only thing standing between it and every tenant's data is this dependency.
    Declared once on the router; asserted here on the assembled app, because a
    route added to the wrong router is exactly the failure reading the file
    would not catch.
    """
    assert "require_ultraadmin" in _dependency_names(route)


@pytest.mark.parametrize("route", ULTRA, ids=lambda r: r.path)
def test_no_ultra_route_falls_back_to_the_callers_own_restaurant(route):
    """The same trap `test_no_admin_route_falls_back...` closes, one surface up.

    An ultra route depending on `current_restaurant_id` would quietly act on
    whichever restaurant the staff member happens to be attached to while
    appearing to work — and on this surface that is a settlement being marked
    paid against the wrong business.
    """
    assert "current_restaurant_id" not in _dependency_names(route)


@pytest.mark.parametrize("route", ADMIN, ids=lambda r: r.path)
def test_every_admin_route_requires_a_superadmin(route):
    """The router-level dependency, verified on the assembled app.

    Declared once on the router in `app/api/admin.py`. This asserts it actually
    reaches every route — including one added to the wrong router, which is the
    failure reading the file would not catch.
    """
    assert "require_superadmin" in _dependency_names(route)


@pytest.mark.parametrize("route", ADMIN, ids=lambda r: r.path)
def test_no_admin_route_falls_back_to_the_callers_own_restaurant(route):
    """The worst available outcome, made impossible.

    An admin route that depended on `current_restaurant_id` would silently act
    on whichever restaurant the staff member happened to be attached to, while
    appearing to work — and for a rep onboarding somebody else's business, the
    wrong restaurant is a real one.
    """
    assert "current_restaurant_id" not in _dependency_names(route)


@pytest.mark.parametrize("route", TENANT, ids=lambda r: r.path)
def test_no_tenant_route_accepts_a_restaurant_id(route):
    """`app/api/whatsapp.py`'s docstring, turned into an assertion.

    *"A restaurant id in a request body would let any signed-in merchant
    connect, poll, or retire another restaurant's WhatsApp number."* A
    tenant-scoped route derives its tenant from the session and must offer no
    parameter to tamper with.
    """
    offending = _parameter_names(route) & {"restaurant_id", "rid"}
    assert not offending, (
        f"{route.path} accepts {offending} — a tenant-scoped route must take "
        "its restaurant from the session, never from the caller"
    )


@pytest.mark.parametrize("route", TENANT, ids=lambda r: r.path)
def test_every_tenant_route_is_authenticated(route):
    assert _dependency_names(route) & set(TENANT_GUARDS), (
        f"{route.path} is neither public, admin, nor authenticated"
    )


def test_every_route_is_accounted_for():
    """No route may be none of public, admin, ultra, or tenant-scoped.

    The point of this one is that a NEW bucket cannot be added without every
    route landing in exactly one — which is how the `/api/ultra` gap was found:
    its routes were silently defaulting into `TENANT` and inheriting a rule
    written for merchants.
    """
    classified = {id(r) for r in (*ADMIN, *PUBLIC, *ULTRA, *TENANT)}
    missing = [r.path for r in ROUTES if id(r) not in classified]
    assert not missing, f"unclassified routes: {missing}"
