"""HTTP-level fixtures for authorisation tests.

WHY THIS PACKAGE EXISTS. Until now nothing in the suite exercised authorisation
over HTTP. Tenant isolation was tested at the SERVICE layer
(`tests/cart/test_service.py`, `tests/taste/test_no_cross_tenant_leak.py`) and
rested, above that, entirely on the `RestaurantId` dependency chain being
correct — untested end to end. When `_sole_restaurant_id` was deleted on
2026-08-26, closing a proven vulnerability, **not one test failed**. That is the
gap this package closes.

AUTHENTICATION USES A REAL COOKIE, not a `dependency_overrides` entry for
`current_user`. Overriding the thing under test proves nothing: these tests have
to walk the same path a browser does — cookie, JWT decode, database load.
"""

from __future__ import annotations

import time

import httpx
import jwt
import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import event
from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.pool import StaticPool

from app.core.db import Base

from app.core.config import settings
from app.core.db import get_session
from app.core.security import create_session_token
from app.models import Restaurant, User, UserRole
from app.models.menu_option import MenuOption, MenuOptionGroup  # noqa: F401
from app.models.user import normalize_name

SECRET = "test-secret-long-enough-for-hs256-signing"

# Only what authorisation touches. Deliberately small — a wide table list hides
# which tables a test genuinely depends on.
_TABLES = [
    Base.metadata.tables[name]
    for name in (
        "restaurants",
        "users",
        # Staff second factors. `app/core/mfa.py`.
        "mfa_credentials",
        "mfa_recovery_codes",
        # ⚠️ THE DELETE ROUTE COUNTS THESE IN THE SAME TRANSACTION that removes
        # a restaurant, and reads `restaurant_documents.blob_name` before the
        # cascade so the files can be removed from the bucket afterwards. They
        # are genuine dependencies of the route, not just of their own tests —
        # omitting one makes every delete test fail on a missing table rather
        # than on anything under test.
        "subscriptions",
        # Cascades off `subscriptions`, so the table must exist for the delete
        # route's cascade to run at all.
        "subscription_charges",
        "restaurant_documents",
        "terms_acceptances",
        # The admin list outer-joins it, so the table has to exist even when
        # no test creates a connection.
        "whatsapp_accounts",
        "whatsapp_account_events",
        # Every admin mutation writes here in the same transaction, so the
        # table is a genuine dependency of the routes, not just of its tests.
        "admin_audit_log",
        # ⚠️ THE AUTHORISATION SWEEP WALKS THE DRAFT ROUTES, so the table has
        # to exist even for tests that never park an onboarding — a missing
        # one surfaces as a 500, which `test_a_superadmin_gets_past_the_gate`
        # cannot tell apart from "past the gate".
        "onboarding_drafts",
        # The menu-import routes are mounted on BOTH routers, so the
        # authorisation sweep walks them and they must be queryable — a
        # missing table would surface as a 500 and read as "past the gate".
        "menu_imports",
        "menu_import_items",
        # Publishing an import writes real menu rows.
        "menu_categories",
        "menu_items",
        # A dish's customization groups serialise with it on every menu
        # read, so the routes cannot answer without them.
        "menu_option_groups",
        "menu_options",
        # The portion ledger. Written by the portions routes and by
        # `place_order`, so it is a dependency of the routes rather than only
        # of its own tests — a missing table is a 500 that reads as "past the
        # gate", which is exactly what the note at the top of this list warns
        # of.
        "inventory_movements",
        # Cascades off a restaurant and is therefore counted by the delete
        # route — found missing only by diffing `_CASCADES` against the
        # production schema.
        # It has a foreign key to `taste_nodes`, so the two come as a pair.
        "taste_nodes",
        "menu_item_taste_edges",
        # WhatsApp sign-in issues and verifies codes against this.
        "login_codes",
        # The dining-room tables (§189). A genuine dependency of the routes
        # rather than only of their own tests: `DELETE /restaurants/{id}`
        # counts them through `_CASCADES`, so a missing table is a 500 on the
        # delete route — this list's stated failure mode.
        "restaurant_tables",
        # The durable inbox. `/api/ultra/voice` reads it directly — it is the
        # only table the voice tracker has, because a finished row is all that
        # survives a transcribed voice note.
        "inbound_messages",
        # ⚠️ EVERYTHING BELOW EXISTS FOR `DELETE /restaurants/{id}`, which
        # counts what it is about to destroy. `_tally` names these tables
        # directly, so a missing one is not a silent under-count — it is a
        # "no such table" 500 that reads as the route being broken.
        #
        # They are also what makes the cascade testable at all: SQLite honours
        # `ON DELETE CASCADE` here because this conftest sets
        # `PRAGMA foreign_keys=ON`, so a test can assert that deleting a
        # restaurant really took its orders with it rather than trusting the
        # model definitions to mean what they say.
        "orders",
        # ⚠️ `settlements._owed` JOINS THESE ON EVERY "WHAT DO WE OWE" QUERY.
        # `split_at` is stamped when a payout SUCCEEDS, so a queued batch is the
        # only thing keeping its orders out of the owed report — the exclusion
        # reads `payout_items.live`, which means any suite that touches orders
        # needs the tables to exist even when it never writes one.
        "payouts",
        "payout_items",
        "order_items",
        "carts",
        # Read by `CartService.get_cart` on every call (§190) — see
        # `tests/cart/conftest.py` for why these are cart dependencies.
        "table_sittings",
        "table_sitting_members",
        "cart_items",
        "catalog_products",
        "courier_accounts",
        "courier_stats",
        "deliveries",
        # The restaurant's own riders, their trips and the diner's verdict.
        # `delivery_pings` hangs off `delivery_runs` rather than off the
        # restaurant, so it is not counted by `_tally` — but the table still has
        # to exist for the cascade to run.
        "delivery_partners",
        "delivery_runs",
        "delivery_pings",
        "order_feedback",
        # ⚠️ READ ON EVERY DISPATCH DECISION. Courier delivery is prepaid, so
        # both `_queue_delivery` and the dispatcher ask whether this restaurant
        # has a wallet and whether it can pay. Omitting the table makes those
        # paths fail on a missing table rather than on anything under test.
        "delivery_wallets",
        "delivery_wallet_entries",
        "wallet_topups",
        # Diners' complaints about this restaurant. Counted by the delete
        # route, and read on every discovery search as a ranking input.
        "support_tickets",
        # Counted by the delete route since `restaurant_feedback` joined
        # `_CASCADES`. Named here for this list's stated reason: a table
        # `_tally` queries and the schema lacks is a "no such table" 500,
        # not a silent under-count.
        "restaurant_feedback",
        # Counted by `_tally` on delete, so a missing table here is a 500
        # rather than an under-count — exactly what the note above warns of.
        "diner_marketing_consent",
        # Counted by `_tally` on delete for the same reason.
        "marketing_templates",
        "campaigns",
        "campaign_recipients",
        # ⚠️ WRITTEN ON EVERY COMPLETION, and counted by the delete route.
        # `set_status` issues a tax invoice in the same transaction that
        # completes an order, so omitting these makes completion fail on a
        # missing table rather than on anything under test.
        "invoices",
        "invoice_lines",
        # Written after every model call, and orphaned rather than cascaded
        # when a restaurant is deleted — so the delete route counts it.
        "llm_calls",
        "diner_addresses",
        "diner_sessions",
        # `ON DELETE SET NULL` rather than cascade — these survive the delete
        # with their restaurant link nulled, which the endpoint reports
        # separately because "orphaned" is not "gone".
        "notifications",
        "outbox_events",
        "processed_messages",
        # ⚠️ SET NULL rather than cascade, like `notifications` above — a
        # deleted restaurant does not un-send its messages, and the invoice
        # still has them. `/api/ultra/messages` reads it.
        "whatsapp_message_usage",
        "preference_signals",
        # The join-the-network form's table. No foreign key to anything — a
        # lead exists before a restaurant does — so it is here purely because
        # the routes that read and write it are mounted below.
        "partner_leads",
    )
]


@pytest_asyncio.fixture
async def sessions():
    engine = create_async_engine(
        "sqlite+aiosqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )

    # SQLite ignores foreign keys unless asked per connection, and `users.
    # restaurant_id` is one. Without this an isolation test could pass for the
    # wrong reason.
    @event.listens_for(engine.sync_engine, "connect")
    def _fk_on(dbapi_connection, _record):  # noqa: ANN001
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all, tables=_TABLES)

    yield async_sessionmaker(
        engine, class_=AsyncSession, expire_on_commit=False, autoflush=False
    )
    await engine.dispose()


@pytest_asyncio.fixture
async def db(sessions) -> AsyncSession:
    async with sessions() as session:
        yield session


@pytest_asyncio.fixture
async def restaurant(db: AsyncSession) -> Restaurant:
    # ⚠️ A PHONE, BECAUSE EVERY ONBOARDED RESTAURANT HAS ONE. Cashfree needs it
    # to register a settlement account, and a fixture without one is not a
    # restaurant this system can actually produce — see the onboarding fixture
    # below, which has always set it.
    r = Restaurant(
        slug="victim", name="Victim Biryani House", owner_phone="919000000001"
    )
    db.add(r)
    await db.commit()
    await db.refresh(r)
    return r


@pytest.fixture(autouse=True)
def _credentials_key(monkeypatch):
    """`attach()` refuses to store a provider token without one, by design."""
    from app.core import crypto

    monkeypatch.setattr(settings, "whatsapp_credentials_key", crypto.generate_key())
    crypto.reset_cache()
    yield
    crypto.reset_cache()


@pytest.fixture(autouse=True)
def _stable_secret(monkeypatch):
    """A fixed signing key, so a token minted here decodes in the app."""
    monkeypatch.setattr(settings, "secret_key", SECRET)


@pytest_asyncio.fixture
async def app(db: AsyncSession):
    """The real routers, with this test's session."""
    from fastapi import FastAPI

    from app.api.admin import router as admin_router
    from app.api.courier import router as courier_router
    from app.api.settlement import router as settlement_router
    from app.api.auth import router as auth_router
    # The menu router is here for the import routes, which are mounted on BOTH
    # families — the tenancy half of that arrangement is only testable with the
    # merchant router present.
    from app.api.menu import router as menu_router
    # The diner's order history: public, and authenticated only by a signed
    # token in the path. Mounted here so the tests that matter — the ones about
    # what a token does NOT open — walk the real route rather than the service
    # behind it.
    from app.api.history import router as history_router
    # The restaurant agreement. Public and authenticated only by a token in the
    # path, like `history` above — and mounted for the same reason: the tests
    # that matter are about what a token does NOT open, which only the real
    # route can answer.
    from app.api.terms import router as terms_router
    # The tier above staff. Mounted alongside the admin router because the
    # tests that matter compare the two — a suite that only ever signed in as an
    # ultraadmin would pass identically if the guard were an alias.
    from app.api.ultra import router as ultra_router
    from app.api.documents import router as documents_router
    # Both halves of the join surface. The public one is the only
    # unauthenticated WRITE in the product, and the staff one is the only way
    # to read a lead back — mounting them together is what lets a test assert
    # that a stranger who can create a lead still cannot list one.
    # The published policies. Mounted so the authz sweep walks them and so
    # `test_legal.py` reads them over HTTP rather than off the filesystem.
    from app.api.legal import router as legal_router
    from app.api.partners import public_router as join_router
    from app.api.partners import router as leads_router
    # Subscription billing: the staff half and BOTH webhook entry points.
    # Mounted together because the tests that matter cross them — a
    # checkout form signed by the admin route is what the return POST then
    # has to verify, and a suite that mocked either half would prove
    # nothing about the pair.
    from app.api.billing import hooks as billing_hooks
    from app.api.billing import router as billing_router
    # The pictures `/dine` shows (§219). Mounted for `pricing`'s reason below:
    # so the authorisation sweep walks it, and so `test_photos.py` goes through
    # the real tenancy chain rather than the router behind it.
    from app.api.photos import router as photos_router
    # Who pays NOKVO's per-order fee. Mounted so the authorisation sweep walks
    # it and so `test_pricing.py` goes through the real tenancy chain rather
    # than the service behind it.
    from app.api.pricing import router as pricing_router
    # The dining-room tables and their QR codes (§189). Mounted for
    # `pricing`'s reason one line up: so the authorisation sweep walks it, and
    # so `test_tables.py` goes through the real tenancy chain rather than the
    # router behind it.
    from app.api.tables import router as tables_router
    # When the kitchen takes orders (§206). Mounted for `pricing`'s reason: so
    # the authorisation sweep walks it, and so `test_hours.py` goes through the
    # real tenancy chain rather than the router behind it.
    from app.api.hours import router as hours_router

    application = FastAPI()
    application.include_router(auth_router)
    application.include_router(admin_router)
    application.include_router(menu_router)
    application.include_router(history_router)
    application.include_router(terms_router)
    application.include_router(ultra_router)
    application.include_router(documents_router)
    application.include_router(legal_router)
    application.include_router(join_router)
    application.include_router(leads_router)
    application.include_router(courier_router)
    application.include_router(settlement_router)
    application.include_router(billing_router)
    application.include_router(billing_hooks)
    application.include_router(pricing_router)
    application.include_router(tables_router)
    application.include_router(hours_router)
    application.include_router(photos_router)
    application.dependency_overrides[get_session] = lambda: db
    return application


@pytest_asyncio.fixture
async def client(app):
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://t") as c:
        yield c


@pytest_asyncio.fixture
async def make_user(db: AsyncSession):
    async def _make(
        name: str,
        *,
        role: UserRole = UserRole.owner,
        restaurant: Restaurant | None = None,
        facebook_user_id: str | None = None,
        google_email: str | None = None,
        google_sub: str | None = None,
    ) -> User:
        """README §76. No `password_hash` any more — every account here is
        made through Facebook, WhatsApp, or Google, the same three proofs
        `app/models/user.py` describes. `google_email`/`google_sub` default
        to unset, which models an account nobody has provisioned yet."""
        user = User(
            name=normalize_name(name),
            role=role,
            restaurant_id=restaurant.id if restaurant else None,
            facebook_user_id=facebook_user_id,
            google_email=google_email,
            google_sub=google_sub,
        )
        db.add(user)
        await db.commit()
        await db.refresh(user)
        return user

    return _make


@pytest.fixture
def graph(monkeypatch):
    """Route every httpx call through a handler the test controls.

    The REAL `MetaOnboardingProvider` runs against this, rather than a fake
    object standing in for it. That matters: the thing most likely to be wrong
    in this flow is request construction — the app secret in the wrong query
    parameter, the app-token form on `debug_token`, the app id read from the
    wrong nesting level of `subscribed_apps` — and a mock asserting on recorded
    kwargs would pass through every one of those.

    Same shape as `tests/channels/conftest.py:http`, duplicated rather than
    imported because pytest does not share fixtures across sibling conftests.
    """

    class Graph:
        def __init__(self) -> None:
            self.requests: list[httpx.Request] = []
            self.handler = lambda request: httpx.Response(200, json={})
            # Every leg answers happily unless a test says otherwise.
            self.token = "business-token"
            self.waba = "waba-1"
            self.pnid = "pnid-1"
            # Facebook Login's legs share `oauth/access_token` and
            # `debug_token` with onboarding, so they are answered by the same
            # handler rather than a second fixture that could drift from it.
            # `CLOUD_API`, or `SMB_APP` for a coexistence number the
            # restaurant still runs on its own handset.
            self.platform_type = "CLOUD_API"
            self.fb_user_id = "fb-user-1"
            self.fb_name = "Nihar Meelala"
            # The app a token was minted for. A test sets this to somebody
            # else's app id to model the confused-deputy case.
            self.token_app_id = None
            # Whether the POST actually takes. False models README §2: Meta
            # accepts the subscription and the list still does not name us.
            self.subscribed = True
            self.healthy = True
            self._posted = False

        def respond(self, handler) -> None:
            self.handler = handler

        def happy(self):
            """The whole flow succeeding, leg by leg."""

            def handle(request: httpx.Request) -> httpx.Response:
                url = str(request.url)
                if "oauth/access_token" in url:
                    return httpx.Response(200, json={"access_token": self.token})
                if "debug_token" in url:
                    return httpx.Response(200, json={"data": {
                        "app_id": self.token_app_id or settings.whatsapp_app_id,
                        "is_valid": True,
                        # Facebook Login reads this; onboarding ignores it.
                        "user_id": self.fb_user_id,
                        "granular_scopes": [{
                            "scope": "whatsapp_business_management",
                            "target_ids": [self.waba],
                        }],
                    }})
                if request.url.path.endswith("/me"):
                    return httpx.Response(
                        200, json={"id": self.fb_user_id, "name": self.fb_name}
                    )
                if "subscribed_apps" in url:
                    if request.method == "POST":
                        self._posted = True
                        return httpx.Response(200, json={"success": True})
                    # A FRESH WABA IS NOT SUBSCRIBED YET. Answering "already
                    # subscribed" on the first read would make every test
                    # short-circuit past the POST, and the subscribe leg would
                    # never actually be exercised.
                    listed = (
                        [{"whatsapp_business_api_data": {
                            "id": settings.whatsapp_app_id, "name": "NOKVO Dine"}}]
                        if (self._posted and self.subscribed) else []
                    )
                    return httpx.Response(200, json={"data": listed})
                if "/register" in url:
                    return httpx.Response(200, json={"success": True})
                if "phone_numbers" in url:
                    return httpx.Response(200, json={"data": [{
                        "id": self.pnid,
                        "display_phone_number": "+91 90000 00001",
                        "verified_name": "Test Kitchen",
                        "quality_rating": "GREEN",
                        # Meta reports this on every number, and it is what
                        # tells a Meta-hosted number from one still living on
                        # the restaurant's own WhatsApp Business app. A test
                        # that omitted it would exercise the null path while
                        # claiming to be the ordinary one.
                        "platform_type": self.platform_type,
                    }]})
                # the WABA node itself
                return httpx.Response(200, json={
                    "id": self.waba,
                    "status": "ACTIVE" if self.healthy else "RESTRICTED",
                    "on_behalf_of_business_info": {"id": "biz-1"},
                })

            self.handler = handle
            return self

    graph = Graph()
    real_client = httpx.AsyncClient

    def _factory(*args, **kwargs):
        def _handle(request: httpx.Request) -> httpx.Response:
            graph.requests.append(request)
            return graph.handler(request)

        kwargs["transport"] = httpx.MockTransport(_handle)
        return real_client(*args, **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", _factory)
    monkeypatch.setattr(settings, "whatsapp_app_id", "1380264684311808")
    monkeypatch.setattr(settings, "whatsapp_app_secret", "app-secret")
    monkeypatch.setattr(settings, "whatsapp_signup_config_id", "config-1")
    return graph


@pytest.fixture
def google(monkeypatch):
    """Route every httpx call for Google's OAuth endpoints through a handler
    this test controls. Same shape as `graph` above, duplicated rather than
    imported for the identical reason its own docstring gives.

    ⚠️ THE `id_token` IS A REAL, SIGNED RS256 JWT, not a hand-written payload
    dict. `google.id_token()` mints one against a throwaway RSA key generated
    once per test, and the mocked JWKS branch serves that key's public half —
    so `app/identity/google.py`'s signature check, `kid` lookup and claim
    validation all run for real. A dict standing in for the token would test
    the assumptions the verification code was written from rather than the
    code itself — README §53's lesson, and the reason every Pidge fixture in
    this repo is a captured response rather than an invention.

    Every field on `Google` is a knob a test can turn before calling
    `id_token()`: `subject` and `email` for who signs in, `email_verified`
    to exercise the one claim `identify()` checks beyond the signature,
    `aud`/`iss` for a token minted for somebody else, `exp_delta` for one
    already expired, and `token_status`/`jwks_status` for a Google that will
    not answer.
    """
    from cryptography.hazmat.primitives.asymmetric import rsa

    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    kid = "test-key-1"

    class Google:
        def __init__(self) -> None:
            self.requests: list[httpx.Request] = []
            self.subject = "google-sub-1"
            self.email = "rep@nokvo.org"
            self.email_verified = True
            self.name = "NOKVO Rep"
            self.aud = "test-google-client-id"
            self.iss = "https://accounts.google.com"
            self.exp_delta = 3600
            #: Non-200 answers from Google's own two endpoints. 200 means
            #: "answer normally"; anything else is returned verbatim.
            self.token_status = 200
            self.jwks_status = 200
            #: Set False to answer the JWKS with an empty key set — the
            #: "no key matches this kid" branch, without a 4xx from Google.
            self.publish_key = True

        def id_token(self) -> str:
            now = int(time.time())
            payload = {
                "iss": self.iss,
                "aud": self.aud,
                "sub": self.subject,
                "email": self.email,
                "email_verified": self.email_verified,
                "name": self.name,
                "iat": now,
                "exp": now + self.exp_delta,
            }
            return jwt.encode(
                payload, private_key, algorithm="RS256", headers={"kid": kid}
            )

        def _jwks(self) -> dict:
            if not self.publish_key:
                return {"keys": []}
            jwk = jwt.algorithms.RSAAlgorithm.to_jwk(
                private_key.public_key(), as_dict=True
            )
            jwk["kid"] = kid
            jwk["use"] = "sig"
            jwk["alg"] = "RS256"
            return {"keys": [jwk]}

        def handle(self, request: httpx.Request) -> httpx.Response:
            self.requests.append(request)
            url = str(request.url)
            if "oauth2.googleapis.com/token" in url:
                if self.token_status != 200:
                    return httpx.Response(
                        self.token_status, json={"error": "invalid_grant"}
                    )
                return httpx.Response(200, json={"id_token": self.id_token()})
            if "googleapis.com/oauth2/v3/certs" in url:
                if self.jwks_status != 200:
                    return httpx.Response(self.jwks_status, text="unavailable")
                return httpx.Response(200, json=self._jwks())
            return httpx.Response(404, text=f"unhandled url in google fixture: {url}")

    google = Google()
    real_client = httpx.AsyncClient

    def _factory(*args, **kwargs):
        kwargs["transport"] = httpx.MockTransport(google.handle)
        return real_client(*args, **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", _factory)
    monkeypatch.setattr(settings, "google_client_id", google.aud)
    monkeypatch.setattr(settings, "google_client_secret", "test-google-secret")

    # ⚠️ THE JWKS CACHE IS MODULE-LEVEL, SHARED ACROSS TESTS ON PURPOSE
    # (`app/identity/google.py` explains why: a per-instance cache would
    # refetch on every real sign-in). That means a key generated in a PRIOR
    # test would otherwise leak into this one — reset it every time.
    from app.identity.google import _JWKSCache
    import app.identity.google as google_module

    monkeypatch.setattr(google_module, "_jwks_cache", _JWKSCache())

    return google


@pytest.fixture
def sign_in():
    """Authenticate the client AS a user, the way a browser is authenticated.

    Sets the cookie on the client rather than passing it per request: httpx
    deprecates per-request cookies because persistence semantics are ambiguous,
    and a browser holds the cookie anyway — which is the thing being modelled.
    """

    def _sign_in(client: AsyncClient, user: User) -> AsyncClient:
        client.cookies.set(
            settings.session_cookie_name, create_session_token(user.id)
        )
        return client

    return _sign_in


# ---------------------------------------------------------------- onboarding


def staged_documents(*kinds, uploaded_by: int = 1) -> list[str]:
    """Handles for KYC documents, without touching object storage.

    ⚠️ A HANDLE IS A SIGNED JWT, NOT A DATABASE ROW, which is exactly why this
    works: `app/kyc/staging.py` mints one from a blob name, a type and a size,
    and `onboard` redeems it. Nothing here needs Spaces configured, so the
    onboarding tests stay about onboarding rather than about storage — the
    storage rules have their own suite in `tests/kyc/`.
    """
    from app.kyc import staging
    from app.models import REQUIRED_KINDS, DocumentKind

    chosen = kinds or REQUIRED_KINDS
    return [
        staging.mint(
            kind=DocumentKind(k) if isinstance(k, str) else k,
            blob_name=f"kyc/pending/{(DocumentKind(k) if isinstance(k, str) else k).value}.pdf",
            content_type="application/pdf",
            size_bytes=1024,
            uploaded_by=uploaded_by,
        )
        for k in chosen
    ]


def onboard_body(**over) -> dict:
    """A valid onboarding payload.

    Every onboarding test goes through here so that adding a required field to
    the gate is one edit rather than one per call site — and so that a test
    which deliberately omits something says so, by overriding it.

    ⚠️ **`restaurant` IS MERGED, NOT REPLACED, AND THAT IS WHAT KEEPS THE
    PROMISE ABOVE.** Dozens of call sites pass `restaurant={"name": ...}` to
    change one thing; under replace semantics every one of them silently
    dropped the required identity fields, so adding a rule to the gate broke
    them all and the "one edit" was a fiction. Merging means a caller names
    only what it cares about — and a test that deliberately omits a required
    field still says so, by passing it as `None`.
    """
    restaurant = {
            "name": "Paradise Biryani",
            "owner_phone": "919000000001",
            # ⚠️ REQUIRED AT CREATE SINCE THE TAX-IDENTITY RULE. A PAN is what
            # the settlement account is registered against, and the turnover
            # declaration decides whether a GSTIN is required alongside it —
            # `RestaurantCreate._tax_identity_is_complete`. Set here, once, so
            # a test that wants to prove the rule overrides it rather than
            # every other test carrying two fields it does not care about.
            #
            # ⚠️ **AND `owner_phone` ABOVE IS REQUIRED BY THE SAME VALIDATOR
            # SINCE §208** — it is the only way an owner ever signs in. It was
            # already set here, which is the only reason that rule landed
            # without touching a dozen call sites; it is load-bearing now rather
            # than incidental, so do not drop it to tidy this up.
            "business_pan": "AAACA0000A",
            "turnover_above_threshold": False,
    }
    restaurant.update(over.pop("restaurant", {}))

    body = {
        "restaurant": restaurant,
        "code": "the-code",
        "plan_code": "basic_1",
        "documents": staged_documents(),
    }
    body.update(over)
    # ⚠️ **A KEY SET TO None IS DROPPED, NOT SENT AS NULL (§215).** A trial is
    # created with NO plan and NO price — `RestaurantCreateIn` refuses a trial
    # that names either, and `None` is naming one. Without this, the only way
    # for a test to say "omit this field" would be to rebuild the whole body by
    # hand, which is the duplication this helper exists to prevent.
    return {k: v for k, v in body.items() if v is not None}


# ------------------------------------------------- the two-call onboarding flow
#
# ⚠️ ONBOARDING BECAME TWO CALLS IN §124, AND MOST TESTS SHOULD NOT CARE.
# Payment is a hard gate before Meta's popup, so creating a restaurant and
# connecting its WABA are now separate routes with a charge in between. The
# tests that are ABOUT that split call the routes directly; everything else —
# PAN validation, the audit log, owner provisioning — is about something the
# split did not change, and would only be made worse by spelling out three
# steps. `onboard` below is the whole flow, so those tests keep saying what
# they mean.


async def pay(db, restaurant_id: int) -> None:
    """Collect the first charge, through the real state machine.

    ⚠️ NOT `status = active` BY HAND. `golive.paid` is keyed on a COLLECTED
    CHARGE with a `mihpayid` behind it, so a test that set the status directly
    would be asserting against a state the application cannot actually produce —
    and would keep passing if the gate were later keyed on something else.
    """
    from sqlalchemy import select

    from app.billing import service
    from app.models import Subscription

    row = await db.scalar(
        select(Subscription).where(Subscription.restaurant_id == restaurant_id)
    )
    assert row is not None, "no subscription to pay for"
    if not row.mandate_txnid:
        row.mandate_txnid = f"nk{row.id}-test-{restaurant_id}"
        await db.commit()

    await service.apply_response(
        db,
        {
            "txnid": row.mandate_txnid,
            "status": "success",
            "mihpayid": f"payu-{restaurant_id}",
            "amount": "7500.00",
            "mode": "UPI",
        },
    )


class _Onboarded:
    """The two responses, readable as though they were one.

    Exposes whichever response actually decided the outcome: a refusal from
    either call is returned as-is, so a test asserting 422 still sees its own
    message rather than a helper's summary.
    """

    def __init__(self, created, connected=None):
        self._created = created
        self._connected = connected

    @property
    def status_code(self) -> int:
        if self._connected is None or self._connected.status_code >= 400:
            return (
                self._created.status_code
                if self._connected is None
                else self._connected.status_code
            )
        return 201

    def json(self) -> dict:
        if self._connected is None or self._connected.status_code >= 400:
            return (
                self._created.json()
                if self._connected is None
                else self._connected.json()
            )
        return {**self._created.json(), **self._connected.json()}

    @property
    def text(self) -> str:
        if self._connected is None or self._connected.status_code >= 400:
            return (
                self._created.text
                if self._connected is None
                else self._connected.text
            )
        return self._connected.text

    @property
    def created(self):
        return self._created

    @property
    def connected(self):
        return self._connected


async def onboard(client, db, **over):
    """Create, pay and connect. Returns the call that decided the outcome."""
    body = onboard_body(**over)
    connect = {
        "code": body.pop("code", "the-code"),
        "waba_id": body.pop("waba_id", None),
        "phone_number_id": body.pop("phone_number_id", None),
    }

    created = await client.post("/api/admin/restaurants", json=body)
    if created.status_code >= 400:
        return _Onboarded(created)

    restaurant_id = created.json()["restaurant"]["id"]
    await pay(db, restaurant_id)

    connected = await client.post(
        f"/api/admin/restaurants/{restaurant_id}/whatsapp/connect", json=connect
    )
    return _Onboarded(created, connected)
