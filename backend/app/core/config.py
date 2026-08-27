"""Application settings.

Everything is read from the environment (or backend/.env), so nothing outside
this module touches os.environ directly.
"""

import secrets
from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env", env_file_encoding="utf-8", extra="ignore"
    )

    # SQLite for now. Switching to Postgres is a URL change and nothing else:
    #   postgresql+asyncpg://user:pass@localhost/nokvo
    database_url: str = "sqlite+aiosqlite:///./nokvo.db"

    # Signs the session cookie. Generated per-process when unset, which means
    # every restart invalidates existing sessions — fine in dev, must be set
    # from the environment anywhere else.
    secret_key: str = ""
    jwt_algorithm: str = "HS256"
    session_ttl_minutes: int = 60 * 24 * 7

    session_cookie_name: str = "nokvo_session"
    # Must be True over HTTPS. Left False so http://localhost works.
    cookie_secure: bool = False

    cors_origins: list[str] = ["http://localhost:3000"]

    # ------------------------------------------------- public-endpoint limits
    #
    # `/api/chat` and `/api/discovery/search` have no login in front of them
    # (README §29, §31), and chat bills per request. These are the numbers that
    # keep an open endpoint from becoming an open tab.

    # Trust `X-Forwarded-For` for the client's identity.
    #
    # MUST stay False unless something in front of this OVERWRITES that header
    # — Container Apps' ingress does. Exposed directly with this on, an abuser
    # sends a different `X-Forwarded-For` on every request, lands in a fresh
    # bucket each time, and the per-client limit does nothing at all. Off, the
    # worst case is that everyone behind one proxy shares a bucket, which
    # throttles honest traffic instead of ignoring dishonest traffic — the
    # right way round to be wrong.
    trust_proxy_headers: bool = False

    # Per client, per minute.
    chat_rate_per_minute: int = 20
    search_rate_per_minute: int = 60

    # Across EVERY client, per hour. The per-client limit assumes an abuser has
    # one address; this one does not assume anything. It is the only control
    # here that bounds the bill no matter how the traffic is spread, so it is
    # the number to set from a budget rather than from a guess about usage.
    chat_ceiling_per_hour: int = 600

    # Menu photos. Pull the connection string from Key Vault — see README §14.
    # Unset means image upload returns 503 rather than failing obscurely.
    azure_storage_connection_string: str = ""
    blob_container: str = "menu-images"

    # Shared secret for `/api/diner/*`, the server-to-server surface the
    # WhatsApp agent uses. Not a diner-facing credential: the diner is
    # identified by the WhatsApp id in the payload, which Meta has already
    # authenticated, and the webhook itself verifies Meta's signature.
    #
    # Unset means the diner API refuses every request. Failing closed matters
    # more here than elsewhere — these endpoints mutate carts, so an empty
    # secret must never mean "no auth required".
    diner_api_key: str = ""

    # Azure Event Hubs, Kafka protocol. Send-only credential — the relay never
    # needs Manage, and a leaked Manage key could delete the hub.
    #
    # UNSET MEANS LOG-ONLY, not an error. Publishing is a consequence of the
    # database write, never a precondition for it, so a missing secret must
    # never be able to stop a restaurant taking orders.
    event_hubs_connection_string: str = ""
    event_hubs_topic: str = "nokvo.orders"

    # ------------------------------------------------------ WhatsApp provider
    #
    # NOKVO reaches WhatsApp through a BSP (Gupshup) until Meta App Review
    # clears, then directly. See README §36.
    #
    # This default applies ONLY to a restaurant onboarding for the first time.
    # The live provider for an existing tenant is `whatsapp_accounts.provider`,
    # a per-tenant column — that is what makes the cutover a restaurant-by-
    # restaurant decision rather than a flag day, and changing this setting
    # must never move a tenant that is already connected.
    whatsapp_provider_default: Literal["gupshup", "meta_cloud"] = "gupshup"

    gupshup_partner_base_url: str = "https://partner.gupshup.io"
    gupshup_partner_email: str = ""
    gupshup_partner_password: str = ""
    # Prefix for the per-tenant Gupshup app name. App names are global within a
    # partner account, so the restaurant slug alone would collide with anyone
    # else's.
    gupshup_app_name_prefix: str = "nokvo-dine"

    # Gupshup does NOT sign its callbacks the way Meta does — there is no
    # X-Hub-Signature-256 to verify. The inbound route is therefore
    # authenticated by a high-entropy token in the URL path, compared in
    # constant time, AND by the payload's phone_number_id resolving to a known
    # tenant. Both must hold.
    #
    # Unset means the Gupshup webhook refuses every request. Same reasoning as
    # `diner_api_key`: an empty secret must never mean "no auth required" on an
    # endpoint that mutates carts.
    gupshup_callback_token: str = ""

    # Where this API is reachable from the public internet, e.g.
    # "https://api.nokvo.dine" or an ngrok URL in development. The inbound
    # callback URL we register with a provider is built from it.
    #
    # It is registered with the PROVIDER, not merely used locally, so getting
    # it wrong does not fail here — it fails silently at Gupshup, which is the
    # §2 trap's shape. `ensure_subscription` therefore reads the registered URL
    # back and compares it to what this produces.
    public_base_url: str = ""

    # Meta's own webhook credentials, for the direct path. Read here rather
    # than from os.environ at the route, per this module's rule — `webhook.py`
    # at the repo root keeps reading them itself because it is stdlib-only and
    # deliberately frozen (README §6).
    #
    # An unset secret means signature verification FAILS CLOSED. It is not
    # "checking is off", it is "this endpoint is open": that exact confusion
    # left a live, publicly-tunnelled endpoint accepting forged `messages`
    # payloads (README §23).
    whatsapp_app_secret: str = ""
    whatsapp_verify_token: str = ""

    # NOKVO Dine's own Meta app id (1380264684311808). Needed alongside the
    # secret above to exchange an Embedded Signup `code` for a business access
    # token, and to recognise NOKVO in a WABA's subscribed_apps read-back.
    #
    # Not a secret — an app id is public — but it belongs here rather than
    # hard-coded, because the test app and the production app are different
    # numbers and a subscription read-back that asserts against the wrong one
    # passes while inbound messages go nowhere. That is README §2's trap with
    # the constant baked in instead of configured.
    whatsapp_app_id: str = ""

    # The Embedded Signup configuration id from the App Dashboard. It carries
    # the permission set and the pre-filled business details the popup shows.
    #
    # Served to the console by `/api/admin/signup-config` rather than baked in
    # as a NEXT_PUBLIC_* build-time value, so moving from the test app to the
    # production app is a backend deploy and not a frontend rebuild.
    #
    # THERE IS DELIBERATELY NO SECOND APP SECRET. `whatsapp_app_secret` above
    # belongs to this same app and is already used for the inbound webhook
    # HMAC; it is also the `client_secret` for the code exchange. Two settings
    # that must always be equal is a bug factory.
    whatsapp_signup_config_id: str = ""

    # The approved authentication template a sign-in code is sent with.
    #
    # A TEMPLATE AND NOT PLAIN TEXT because free-form messages are confined to
    # the 24-hour customer service window, and somebody signing in has by
    # definition not just messaged us. See `payloads.authentication_template`.
    #
    # It has to be created and approved on each sending WABA, which nothing
    # here can do — an unset value therefore REFUSES to send rather than
    # falling back to text that would deliver for the few owners inside the
    # window and vanish for everyone else. A login that works for some people
    # is harder to diagnose than one that works for nobody.
    whatsapp_login_template: str = ""
    whatsapp_login_template_language: str = "en"

    # NOKVO'S OWN WhatsApp number, which sends every sign-in code.
    #
    # NOT the restaurant's. Sending from the restaurant's own WABA was the
    # first design and carried a circular dependency that only shows up on the
    # worst day: an owner whose WhatsApp connection is broken could not receive
    # the code that would let them sign in and see that it was broken. One
    # sender removes that, and removes 300 per-restaurant template approvals
    # with it — a template is a WABA-scoped asset and cannot be shared, so
    # per-restaurant sending means per-restaurant templates.
    #
    # It is also the more honest sender. An authentication code arriving from
    # the restaurant's own business number is a strange thing to receive; one
    # from NOKVO Dine is what it actually is.
    #
    # UNSET MEANS REFUSE, like `whatsapp_credentials_key`. The degraded
    # behaviour would be silence — a code accepted and never delivered — which
    # is the failure that costs the most to diagnose.
    platform_phone_number_id: str = ""
    platform_access_token: str = ""
    # The deliberate local-development escape hatch. Loud at startup, and must
    # never be set anywhere a provider can reach.
    allow_unsigned_webhooks: bool = False

    # How often the onboarding reconciler polls Gupshup for accounts that are
    # mid-signup. Gupshup documents no completion webhook, so polling is the
    # only way an account ever reaches `live`.
    onboarding_poll_seconds: float = 30.0

    # Fernet key (or comma-separated keys, newest first) for provider tokens at
    # rest. From Key Vault: nokvo-dine-kv-82cdcc / whatsapp-credentials-key.
    #
    # UNSET MEANS REFUSE. Unlike the event-hubs string, this one cannot degrade
    # to a no-op: the degraded behaviour would be storing tokens in plaintext,
    # which looks like it worked.
    whatsapp_credentials_key: str = ""

    # Whether NOKVO's OWN Meta app can carry production traffic — i.e. Advanced
    # `whatsapp_business_messaging` and `whatsapp_business_management` have
    # been APPROVED for app 1380264684311808.
    #
    # DEFAULT FALSE, and the migration preflight refuses every Gupshup→Meta
    # cutover while it is. A flag rather than a live App Review query on
    # purpose: README §2 records `devtools_app_review` reporting things the
    # dashboard contradicts, and a migration that destroys a restaurant's
    # ability to take orders must not be gated on a surface known to be
    # unreliable. Set it by hand, after checking the dashboard.
    meta_tech_provider_ready: bool = False

    # Cross-restaurant taste sharing. DEFAULT OFF, and it stays off until
    # the privacy policy the App Review submission points at describes
    # preference sharing between businesses. Everything else in the feature
    # can ship dark: the graph fills up, and `ReplyComposer` renders nothing
    # from it, so turning it on later is a config change with real data
    # already behind it.
    #
    # Off also means byte-identical prompts to today's, which is what makes
    # "fall back to the normal path" testable rather than asserted.
    taste_graph_enabled: bool = False
    # Budget for the profile lookup on a diner's WhatsApp turn. Two indexed
    # queries; anything approaching this means something is wrong, and the
    # right response is a normal reply rather than a late personalised one.
    taste_profile_timeout_ms: int = 300

    @property
    def secret_key_is_ephemeral(self) -> bool:
        return not self.secret_key


settings = Settings()

if settings.secret_key_is_ephemeral:
    settings.secret_key = secrets.token_urlsafe(48)
