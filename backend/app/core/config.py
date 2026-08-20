"""Application settings.

Everything is read from the environment (or backend/.env), so nothing outside
this module touches os.environ directly.
"""

import secrets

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
