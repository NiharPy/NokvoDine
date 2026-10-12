"""Application settings.

Everything is read from the environment (or backend/.env.dev), so nothing
outside this module touches os.environ directly.
"""

import os
import secrets
from typing import Literal

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

#: The dotenv file a LOCAL process reads, relative to the working directory —
#: so `backend/.env.dev` when running from `backend/`, which is where uvicorn
#: and pytest are started.
#:
#: ⚠️ THE DEFAULT IS THE DEVELOPMENT FILE, AND NAMING IT `.env` AGAIN WOULD
#: UNDO THE SPLIT. `.env` is the name that gets copied between machines — it is
#: how `.env.bak` ended up carrying a live token — so the file a laptop reads
#: is now called what it is. A file named `.env.dev` sitting next to a
#: `DATABASE_URL` pointing at production reads as wrong at a glance; a file
#: named `.env` does not.
#:
#: ⚠️ IT IS NOT CONSULTED IN PRODUCTION AND MUST NOT BE. The containers get
#: their values from the real environment, put there by `env_file:` in
#: `docker-compose.prod.yml` reading `/opt/nokvo/.env.prod`; no `.env.dev`
#: exists in the image, and `.dockerignore` keeps every `.env*` out of the
#: build context so none can. Pydantic tolerates a missing `env_file`, so this
#: is simply inert there.
#:
#: `ENV_FILE` overrides it for the rare case of running two configurations
#: against one checkout. It is deliberately not `ENVIRONMENT`: which file to
#: read and which deployment this is are different questions, and conflating
#: them would mean `ENVIRONMENT=production` on a laptop started reading a file
#: that laptop should never have.
_ENV_FILE = os.environ.get("ENV_FILE", ".env.dev")


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=_ENV_FILE, env_file_encoding="utf-8", extra="ignore"
    )

    # SQLite for now. Switching to Postgres is a URL change and nothing else:
    #   postgresql+asyncpg://user:pass@localhost/nokvo
    database_url: str = "sqlite+aiosqlite:///./nokvo.db"

    # Pilot switches; published WhatsApp Flows are managed separately.
    ordering_fast_checkout: bool = False
    # README §103. Off by default and never auto-published: the flow it
    # sends can never be edited once it is.
    ordering_flow_v2_enabled: bool = False
    ordering_batch_enabled: bool = False
    #: Take a diner's money before the kitchen sees the order, and settle the
    #: restaurant's share by Cashfree Easy Split.
    #:
    #: ⚠️ THIS CHANGES WHAT `place_order` PRODUCES. With it on, an order is born
    #: `pending_payment` and no console sees it until Cashfree says it is paid.
    #: A restaurant without a settlement account would simply stop receiving
    #: orders — see `app/orders/payments.enabled`, which requires a vendor id on
    #: the row as well as this switch.
    diner_payments_enabled: bool = False
    #: Whether Cashfree allocates the restaurant's share, or a human does.
    #:
    #: ⚠️ **TRUE IS THE DESIGNED SYSTEM. FALSE IS A STOPGAP WITH A LEDGER.**
    #: Easy Split is not enabled on the production merchant account — Cashfree
    #: refuses vendor creation with "Merchant not enabled with easy splits" —
    #: and activation is an account-manager conversation with no timeline. With
    #: this false, NOKVO collects the whole order total and OWES the restaurant
    #: its share, which `GET /api/ultra/settlements` reports and a human pays
    #: by bank transfer.
    #:
    #: ⚠️ THAT MEANS NOKVO HOLDS THE RESTAURANT'S MONEY, which is exactly the
    #: arrangement §132 avoided by having Cashfree do the allocating. It is a
    #: deliberate temporary trade, not the design. Flip this true the day Easy
    #: Split is enabled and the manual ledger empties itself.
    # ⚠️ DEFAULT OFF, AND THE DEFAULT IS THE POINT. Production has had this
    # `false` since before the flag was noticed here, so nothing changes there
    # — but the code defaulted to ON, which meant any new deployment, any
    # developer machine and every test created Cashfree Easy Split vendors by
    # accident. Registering a settlement destination is the one thing in this
    # system that sends money outward; it should never be what happens when
    # nobody chose.
    #
    # With it off, `api/settlement.py` registers no vendor and
    # `app/orders/settlements.py` is the stopgap: a human transfers the
    # restaurant's share against the ledger and stamps `split_at`.
    diner_payments_split_enabled: bool = False
    # Minutes of diner silence after which an in-progress order is forgotten
    # and the next message starts fresh — see `app/chat/idle.py`. A setting
    # rather than a constant because it is a judgement about diners, not about
    # correctness, and tuning it must not need a deploy. 0 disables the reset.
    ordering_idle_reset_minutes: int = 15
    # README §110. The consolidated checkout form: options, quantities, address
    # and confirmation in one flow. Off by default and never auto-published.
    #
    # ⚠️ **"OFF BY DEFAULT" IS A FACT ABOUT THIS LINE, NOT ABOUT PRODUCTION, AND
    # READING IT THE OTHER WAY COST §204.** Production is `/opt/nokvo/.env.prod`,
    # synced from Key Vault on every deploy: `ordering-flow-v3-enabled` has been
    # `true` since 2026-09-10 and `ordering-flow-v3-published` since 2026-09-11,
    # scoped to `[1]`. Ask `Diagnose / checkout`, which prints both from the
    # running container; never infer a deployment from a default here.
    ordering_flow_v3_enabled: bool = False
    # ⚠️ SEPARATE FROM `enabled`, because a DRAFT flow renders only for people
    # holding a role on the Meta app. Turning the feature on sends the form to
    # the rehearsal audience; flipping this sends it to diners, and it can only
    # be flipped honestly once the flow has actually been published.
    #
    # ⚠️ **AND `NOKVO Dine order v3.5` WAS PUBLISHED BY HAND ON 2026-10-09, SO
    # THE REHEARSAL AUDIENCE NO LONGER EXISTS FOR THIS FLOW.** The split above
    # describes a DRAFT: that is what renders to role-holders only. A published
    # flow renders for everyone, so `enabled` alone is now a release rather than
    # a rehearsal — and `ordering_pilot_restaurant_ids` scopes by tenant, not by
    # diner. See README §202.
    #
    # ⚠️ **UNTIL THIS IS SET, EVERY v3 SEND STAMPS `mode: draft` ON A FLOW THAT
    # IS NOT ONE.** `order_flow_v3._send` passes `draft=not ...published`, which
    # was true and is not any more. What Meta does with that combination is not
    # established here; flip this before `enabled`, not after.
    ordering_flow_v3_published: bool = False
    # README §191. The dine-in order, taken entirely inside one Flow: the menu
    # with photographs, the table's shared cart, and the pay button. Off by
    # default and never auto-published, for `ordering_flow_v3_*`'s reasons.
    #
    # ⚠️ **TWO FLAGS AGAIN, AND THE SECOND ONE IS THE HONEST ONE.** A DRAFT flow
    # renders only to a number holding a role on the Meta app (§44), so turning
    # the feature on sends the form to the rehearsal audience. Flipping
    # `published` sends it to diners, and it can only be flipped truthfully once
    # the flow has actually been published.
    # ⚠️ **PUBLISH A FLOW THE MOMENT IT IS PROVISIONED AND VALIDATES CLEAN
    # (§229).** `activate()` creates all seven flows for a new tenant and
    # nothing published them, so a restaurant went live with seven DRAFTS —
    # objects that render only to a number holding a role on the Meta app. The
    # engineer who had to notice and run `flows publish` was the product's last
    # manual step, and §196's sentence applies to it exactly: a capability
    # whose only mechanism is a person is a capability that is usually off.
    #
    # ⚠️ **WHAT MAKES THIS SAFE IS THAT FAILING IS SAFE.** Publishing needs a
    # verified business and healthy messaging quality, neither of which this
    # code can assert, so it will sometimes be refused. A refusal leaves the
    # flow a DRAFT, and since §228 a DRAFT is DECLINED rather than sent — the
    # diner gets the conversational path instead of a card that does nothing.
    # So the worst case of auto-publishing is the behaviour we already had.
    #
    # ⚠️ **AND IT ONLY EVER PUBLISHES A FLOW META HAS ALREADY VALIDATED.** Each
    # provisioner reads `validation_errors` back and refuses to store the id at
    # all when Meta reports any, so nothing reaches the publish step without a
    # clean layout. What it cannot check is a form that validates and still
    # reads badly — that is what `flows probe` and `flow-published`'s preview
    # URL are for, and the cost of this switch is that the rehearsal is no
    # longer automatic. Turn it off to get the rehearsal back.
    flows_autopublish: bool = True
    ordering_table_flow_enabled: bool = False
    ordering_table_flow_published: bool = False
    # How long a table sitting may sit untouched before the sweeper closes it.
    #
    # ⚠️ **NOT `ordering_idle_reset_minutes`, WHICH IS 15.** §190 said to model
    # the backstop on that setting and it meant the pattern, not the number: a
    # fifteen-minute timeout closes a table between courses, destroying the
    # shared cart of people who are still eating. Three hours is a long meal
    # plus lingering.
    #
    # ⚠️ **AND IT IS DELIBERATELY GENEROUS, BECAUSE THE TWO FAILURES ARE NOT
    # EQUAL.** Closing too late leaves a diner unable to order delivery until
    # the sweeper catches up (§190's failure mode, which is why this exists).
    # Closing too early takes a cart away from people mid-meal and cancels a
    # round they were about to pay for. The second is worse, so err long.
    #
    # ⚠️ **NO `ordering_` PREFIX ON PURPOSE.** Every `ordering_*` flag is scoped
    # by `ordering_pilot_restaurant_ids` below, and a safety net must not be
    # pilot-scoped: the tenants it protects are exactly the ones with dine-in
    # turned on, which is a per-restaurant column and not a rollout cohort.
    dine_in_sitting_idle_minutes: int = 180
    # README §205. A table's rounds go to the kitchen unpaid and the whole visit
    # is settled once, by staff, at the end — instead of each round being paid
    # for before the kitchen sees it.
    #
    # ⚠️ **OFF UNTIL THERE IS A WAY TO COLLECT, AND THAT IS NOT CAUTION — IT IS
    # THE DIFFERENCE BETWEEN THIS AND A FREE RESTAURANT.** With it on and no
    # settle path, every round reaches the kitchen, nobody is ever charged, and
    # `sittings.close` refuses every table forever because they all owe. Half of
    # this change is worse than either end of it.
    #
    # ⚠️ **AND GATING THE BIRTH STATUS IS WHAT MAKES THE REST INERT.** Everything
    # else §205 added — `sittings.tab`, the `Unsettled` refusal, the sweeper's
    # skip — is keyed on a round that is unpaid AND in `COUNTED`. With this off a
    # dine-in round is born `pending_payment`, which `OWED` excludes, so the tab
    # is always zero and every one of those paths behaves exactly as it did
    # before. One switch, one behaviour.
    # ⚠️ **RETIRED IN §230 — IT IS `restaurants.dine_in_running_tab` NOW.** A
    # deployment-wide boolean was the wrong shape for a COMMERCIAL TERM: it
    # decides what a diner is told after every round, whether §209's round
    # confirmation and "Order more" button are reachable, and whether a dine-in
    # order is born `new` or `pending_payment` — i.e. whether the kitchen can
    # see it. Two kitchens cannot both be right about one switch. Deleted rather
    # than left unread, for `ordering_pilot_restaurant_ids`' reason (§227): a
    # setting nothing consults is a setting somebody will set and then wonder
    # about. A value left in a .env or Key Vault is ignored.
    # ⚠️ EMPTY MEANS EVERY RESTAURANT, NOT NONE. Every `ordering_*` flag above
    # and voice below is scoped by this list, so leaving it empty while turning
    # one of them on ships that feature to every tenant at once.
    # ⚠️ **RETIRED IN §227 — EVERY RESTAURANT GETS EVERY FEATURE.** This was
    # a tenant cohort: a list of restaurant ids that, with each feature's own
    # deployment switch, decided who got it. It is gone rather than emptied,
    # because an empty list and a stale one are indistinguishable at a glance
    # and the stale reading is the expensive one — it held `[1]`, an id no
    # restaurant has, while the only tenant was 15, so SIX features were off
    # for the one kitchen trading on them and the report that should have said
    # so named the list as ordinary configuration (README §223).
    #
    # Each feature keeps its own switch, which is the honest unit: whether a
    # deployment has a capability turned on is a different question from which
    # tenants are allowed it, and the answer to the second is now 'all of
    # them'. A restaurant that cannot use a feature is described by its own
    # data — no tables to scan, no settlement account — not by a cohort.

    # ------------------------------------------------------- marketing campaigns
    #
    # README §129. What a restaurant pays NOKVO for one message to one diner.
    #
    # ⚠️ A SETTING RATHER THAN A CONSTANT, BECAUSE META'S PRICE MOVES. India's
    # marketing rate went from ₹0.7846 to ₹0.8631 — about 10% — in one step, and
    # with 18% GST that is ₹1.0185 landed. NOKVO has no GSTIN, so none of that
    # GST comes back. A hardcoded sale price would have kept selling at the old
    # margin right through the next rise, and the first sign would be an
    # invoice.
    marketing_price_paise: int = 150

    # ⚠️ THE PRICE MAY NEVER GO UNDER THIS, AND A QUOTE THAT WOULD IS REFUSED
    # RATHER THAN DISCOUNTED. It is Meta's landed cost per message. Selling
    # below it is not a promotion, it is paying diners' message costs on a
    # restaurant's behalf — at a volume the restaurant chooses.
    #
    # Raise it when Meta raises theirs. `pricing.quote` reads both.
    marketing_cost_floor_paise: int = 102

    # ⚠️ PROTECTS THE WABA'S QUALITY RATING, WHICH IS NOT OURS TO SPEND. A diner
    # who gets too many promotions blocks the number; enough blocks downgrade
    # the messaging tier, and the tier is shared with ordering, sign-in codes
    # and order updates. The cap is per diner per restaurant.
    marketing_max_per_diner_per_week: int = 2

    # How many campaign messages one drain may send. Bounded for the same
    # reason every other loop in this system is — see `messaging/notifier.py`.
    marketing_send_batch: int = 50

    # ----------------------------------------------------- voice note ordering
    #
    # README §125. A diner sends a voice note; Deepgram Nova-3 transcribes it
    # and the TEXT goes through the existing ordering pipeline unchanged.
    #
    # ⚠️ VOICE REQUIRES THE DURABLE QUEUE, and `InboxWorker.start` refuses to
    # boot if it is asked for without one. Transcription takes seconds and may
    # fail; a FastAPI background task has nowhere to put either fact, so the
    # message has to be a row before the work starts.
    inbound_queue_enabled: bool = False
    #: Whether the cancellation sweeper may actually DESTROY a restaurant 30
    #: days after its term ended. README §182.
    #:
    #: ⚠️ **DEFAULTS FALSE, AND THIS IS THE ONLY FLAG IN THIS FILE GUARDING AN
    #: UNATTENDED HARD DELETE.** Every other job here sends a message or moves
    #: a status; this one runs `delete_restaurant`'s sixteen-table cascade on a
    #: timer, with nobody watching and no undo. Shipping it on by default would
    #: mean the first deployment of §182 could destroy a tenant before anybody
    #: had watched the term-end half behave for a single restaurant.
    #:
    #: ⚠️ THE TERM-END HALF IS NOT GATED BY THIS. Shutting a kitchen whose
    #: owner cancelled is reversible and is the service they asked to end; only
    #: the destruction waits for somebody to say yes.
    cancellation_purge_enabled: bool = False
    voice_ordering_enabled: bool = False
    deepgram_api_key: str = ""
    # ⚠️ `multi` AND `te` ARE EXCLUSIVE, AND THE CHOICE IS DEPLOYMENT-WIDE.
    # Nova-3's multilingual code-switching covers English, Spanish, French,
    # German, Hindi, Russian, Portuguese, Japanese, Italian and Dutch — TELUGU
    # IS NOT IN IT. Telugu exists on Nova-3 only as the monolingual `te`, which
    # then does not code-switch with English. `multi` is the default because a
    # Hyderabad diner mixing English into Hindi is the common case and a
    # Telugu-only setting would mishear all of them; picking `te` is a decision
    # about every restaurant on the deployment, not one of them.
    deepgram_language: Literal["multi", "te"] = "multi"
    voice_max_bytes: int = 5 * 1024 * 1024
    voice_max_seconds: int = 120
    voice_min_confidence: float = 0.75
    # The Gupshup media download in `chat/voice.py` has never run against a live
    # app and has no test. It stays off, and with App Review cleared there is no
    # tenant it would serve — see the provider note below.
    voice_gupshup_enabled: bool = False

    # Signs the session cookie. Generated per-process when unset, which means
    # every restart invalidates existing sessions — fine in dev, must be set
    # from the environment anywhere else.
    secret_key: str = ""
    jwt_algorithm: str = "HS256"

    # ---------------------------------------------------------- environment
    #
    # ⚠️ WHICH DEPLOYMENT THIS PROCESS IS, AND THE ONLY SETTING THAT CHANGES
    # WHAT THE CODE IS WILLING TO DO. Until this existed nothing in the
    # application knew — `sentry_environment` was a label nothing read — so a
    # laptop pointed at the production `DATABASE_URL` would start all nine
    # background loops against real data: the SLA sweeper auto-cancelling real
    # orders, the notifier messaging real diners, the dispatcher booking real
    # couriers with real money. Silently, within seconds of `uvicorn` starting.
    #
    # ⚠️ THE DEFAULT IS `development`, AND IT IS THE SAFE DIRECTION. Forgetting
    # to set this makes a process CAUTIOUS, not dangerous — and production
    # cannot forget, because `app/core/deployment.py` refuses to start when this
    # disagrees with what the database says it is. See README §69.
    environment: Literal["development", "production"] = "development"

    #: ⚠️ WHO A NON-PRODUCTION PROCESS MAY MESSAGE ON WhatsApp. E.164 digits, no
    #: '+'. Anything else is logged in full and dropped at the channel, so a
    #: developer's own phone still receives everything while a real diner cannot
    #: be messaged by a laptop holding production credentials.
    #:
    #: Empty in production, where it is not consulted at all.
    dev_allowed_recipients: list[str] = []

    @property
    def is_production(self) -> bool:
        return self.environment == "production"

    # ------------------------------------------------------ observability
    #
    # ⚠️ `debug` DECIDES THE LOG FORMAT, not the behaviour of anything else.
    # True gives a human-readable console renderer; False gives JSON on stdout,
    # which is what Promtail ships to Loki. Default False so a deployment that
    # forgets to set anything still produces machine-readable logs — the wrong
    # default here means a whole log store of ANSI escape codes.
    debug: bool = False

    log_level: str = "INFO"

    # Sentry. Unset is inert, which is what development wants.
    #
    # ⚠️ THE FREE TIER IS 5,000 EVENTS A MONTH AND A FAILING LOOP CAN SPEND IT
    # IN AN HOUR. A loop ticking every five seconds that raises on each tick is
    # 720 events per hour, so `app/core/observability.py` rate-limits errors per
    # loop. Without that the quota is gone during the one incident it was for.
    sentry_dsn: str = ""
    sentry_traces_sample_rate: float = 0.05
    #: Named on every event so one Sentry project can hold staging and
    #: production without them being mistaken for each other.
    sentry_environment: str = "development"

    # ⚠️ `/metrics` NAMES DEPLOYMENTS, TENANTS AND VOLUMES. It is scraped over
    # the droplet's loopback by Prometheus and must never be published; Caddy
    # does not route it. This flag exists so the test suite can run without a
    # global registry accumulating series across tests.
    metrics_enabled: bool = True

    # ------------------------------------------------------- object storage
    #
    # DigitalOcean Spaces, which is S3-compatible — see `app/core/storage.py`,
    # whose docstring promised this seam. Unset falls back to the Azure
    # connection string below, so a deployment can cut over one at a time.
    spaces_key: str = ""
    spaces_secret: str = ""
    spaces_bucket: str = ""
    spaces_region: str = "blr1"
    #: The CDN hostname images are served from. Separate from the origin
    #: endpoint because the bucket and its CDN are different hostnames, and it
    #: is the CDN one that belongs in a URL a diner loads.
    spaces_cdn_host: str = ""

    @field_validator("spaces_region", mode="before")
    @classmethod
    def _lowercase_region(cls, value):
        """⚠️ DIGITALOCEAN PRINTS REGIONS IN CAPS AND ACCEPTS THEM IN LOWERCASE.

        The console shows `SFO3`, so that is what gets copied into an env file.
        The endpoint hostname is lowercase, and — the part that actually bites —
        the region name is an input to the SigV4 signature, so a capitalised one
        produces `SignatureDoesNotMatch`, an error that says nothing whatsoever
        about capitalisation and sends whoever hit it looking at their secret.

        Normalising here rather than at each use site means every caller
        (`_spaces`, `_public_url`, and anything added later) gets it right
        without having to know.
        """
        return value.strip().lower() if isinstance(value, str) else value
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

    # ⚠️ WHICH SOCKETS MAY ASSERT A CLIENT IP. `trust_proxy_headers` alone is
    # not enough and never was: it says "believe the header", not "believe it
    # from whom". Anything that can open a TCP connection to the app could then
    # name its own bucket, which is worse than no limiter because it looks like
    # one.
    #
    # In the deployment only Caddy can reach the app — it is the sole container
    # on both networks and the only published port — so this defaults to the
    # Docker bridge ranges. A request arriving from anywhere else has its
    # forwarded header IGNORED, not rejected: rejecting would break local
    # development, ignoring degrades to the socket address, which is correct.
    #
    # RFC1918 rather than a single address because Docker assigns the proxy's
    # IP from a pool that changes when the network is recreated, and a hardcoded
    # address would fail open on the first `compose down`.
    trusted_proxy_cidrs: list[str] = [
        "172.16.0.0/12",
        "192.168.0.0/16",
        "10.0.0.0/8",
        "127.0.0.0/8",
    ]

    # ⚠️ SHARED RATE-LIMIT STATE. In-memory counters live per uvicorn worker, so
    # two workers means DOUBLE every configured limit and the two never agree —
    # and a deploy resets them, handing a sustained abuser a fresh allowance
    # every time we ship. Redis makes one view of it.
    #
    # Unset falls back to in-memory, which is right for development and for the
    # test suite: a limiter that REFUSED to work without Redis would make the
    # offline suite need a server.
    redis_url: str = ""

    # ⚠️ A SPEND CAP, NOT A RATE CAP, AND THE DISTINCTION IS THE POINT.
    # `/api/chat` is unauthenticated by design and costs real Azure money per
    # call. A per-minute limit bounds how fast the bill grows; it does not bound
    # the bill. This does. Counted over `llm_calls` (README §66), which already
    # records every call's tokens.
    #
    # 2,000,000 tokens a day is far above any plausible real day and far below
    # a runaway. Reaching it means something is wrong, and refusing is the
    # cheaper wrong answer.
    llm_daily_token_cap: int = 2_000_000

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
    # ------------------------------------------------------------------- mail
    #
    # SMTP, the product's only mail sender. Unset on a deployment is a supported
    # state: `build_mailer()` returns a `NullMailer` and nothing else changes.
    # See README §89.
    #
    # ⚠️ SMTP REPLACED AN AZURE COMMUNICATION SERVICES CLIENT (§88) THAT NEVER
    # SENT A MESSAGE, because no ACS resource was ever provisioned. This runs
    # against a mailbox that already exists.
    smtp_host: str = ""

    # ⚠️ 465 MEANS IMPLICIT TLS AND EVERYTHING ELSE MEANS STARTTLS. Both are
    # called "TLS" and choosing the wrong one does not fail cleanly — it hangs
    # until the timeout, because each side waits for the other to speak first.
    smtp_port: int = 587
    smtp_use_tls: bool = True

    smtp_username: str = ""

    # ⚠️ A CREDENTIAL. For Gmail this is an app password, not the account
    # password, and it belongs in Key Vault beside `database-url` and
    # `storage-connection-string` (README §14) — never in a compose file or a
    # tracked template.
    smtp_password: str = ""

    # ⚠️ MUST BE THE AUTHENTICATED MAILBOX OR ONE OF ITS VERIFIED ALIASES.
    # Gmail silently rewrites anything else to the account that authenticated,
    # so a mismatch does not bounce — it arrives, from the wrong sender, and
    # nothing local says so. Empty falls back to `smtp_username`, which is the
    # only value guaranteed to be correct.
    smtp_from_email: str = ""
    smtp_from_name: str = "NOKVO Dine"

    # ⚠️ SHORT, BECAUSE THE ONLY CALLER IS ON META'S CLOCK. The support-ticket
    # email is sent from inside a WhatsApp webhook, after the ticket is already
    # committed; a slow mail server must not turn into a slow webhook and a Meta
    # retry. It bounds both the socket and the wait on the worker thread.
    email_timeout_seconds: float = 4.0

    event_hubs_connection_string: str = ""
    event_hubs_topic: str = "nokvo.orders"

    # ------------------------------------------------------ WhatsApp provider
    #
    # NOKVO reached WhatsApp through a BSP (Gupshup) until Meta App Review
    # cleared. It cleared on 2026-08-26, so every number is Meta Cloud now and
    # this default says so. See README §36 and §125.
    #
    # ⚠️ NOTHING READS THIS SETTING. The value that actually decides a new
    # connection is `WhatsAppAccount.provider`, whose column default is
    # `meta_cloud` and which `onboarding/service.py` passes explicitly anyway.
    # Flipped rather than deleted so that anyone who finds it and sets it is
    # not led into believing they have moved a tenant: the live provider for an
    # existing tenant is that per-tenant column, and no setting may move it.
    whatsapp_provider_default: Literal["gupshup", "meta_cloud"] = "meta_cloud"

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

    # ------------------------------------------------------------- couriers
    #
    # Uber Direct's status callbacks, authenticated the same way Gupshup's are:
    # a high-entropy token in the URL path, compared in constant time, because
    # Uber's callback is aimed at one URL for the whole platform and carries no
    # tenant of ours in it. Unset refuses every request.
    delivery_callback_token: str = ""

    # ------------------------------------------------------- delivery wallet
    #
    # ⚠️ ONE NOKVO MERCHANT ACCOUNT, NOT ONE PER RESTAURANT. Restaurants are
    # paying NOKVO to prepay for couriers, so these are platform credentials
    # and belong here — not in an encrypted per-tenant blob like
    # `courier_accounts.credentials_encrypted`, which exists because each
    # restaurant has its own relationship with each courier. Getting that
    # distinction wrong would put a shared secret in a tenant's row.
    #
    # Unset means top-ups REFUSE rather than degrade. There is no sensible
    # fallback for taking money.
    razorpay_key_id: str = ""
    razorpay_key_secret: str = ""

    # The webhook secret, set in Razorpay's dashboard against the endpoint.
    #
    # ⚠️ UNSET FAILS CLOSED, and the difference from `uber_webhook_secret`
    # above is deliberate. Uber's path token is a second credential, so an
    # unset body-signature there still leaves a check standing. This endpoint
    # CREDITS MONEY on what it is told, and an unset secret is not "checking is
    # off" — it is an endpoint that will top up any wallet for anyone who finds
    # the URL. README §23 records the day that exact confusion left a live
    # webhook accepting forged payloads.
    #
    # ⚠️ AND THIS IS THE DELIVERY WALLET, NOT BILLING. §131 moved subscriptions
    # and campaigns from PayU to Cashfree and left this alone: the wallet's
    # top-up path is a different product with a different endpoint, and folding
    # it into that migration would have been scope nobody asked for. The README
    # still says the wallet should follow one day.
    razorpay_webhook_secret: str = ""

    billing_callback_token: str = ""

    # PayU subscription billing credentials. Campaign and diner one-off
    # payments may continue using Cashfree during this migration; subscription
    # mandates and recurring debits use PayU exclusively.
    payu_key: str = ""
    payu_salt: str = ""
    payu_callback_token: str = ""
    payu_mode: Literal["test", "live"] = "test"

    # ------------------------------------------------------------- Cashfree
    #
    # README §131. Replaces the PayU block above wholesale — one merchant
    # account, platform-level, for the reason that block gives: restaurants pay
    # NOKVO, so these are not per-tenant credentials.
    #
    # Unset means subscriptions and campaign payments are INERT. There is no
    # sensible fallback for taking money, and `app/billing/cashfree.py` refuses
    # rather than degrading.
    cashfree_app_id: str = ""
    cashfree_secret_key: str = ""

    # ⚠️ A SEPARATE SECRET FROM THE API CREDENTIAL, AND IT IS THE WHOLE SECURITY
    # SURFACE OF THE WEBHOOK. Cashfree signs `timestamp + RAW BODY` with it —
    # the inverse of PayU, which hashed a named field list with the same salt it
    # authenticated with. Unset does not mean "checking is off": it means this
    # deployment would accept any party's claim that a restaurant has paid.
    # `cashfree.verify_webhook` returns False on it, loudly.
    cashfree_webhook_secret: str = ""

    # ⚠️ EXPLICIT, AND NEVER INFERRED FROM THE CREDENTIAL. Sniffing a key prefix
    # to pick a host is how a live credential ends up talking to sandbox and
    # looking like it worked. Both directions are refused at boot by
    # `app/core/deployment.py:check_settings()` — production on `sandbox` would
    # put a real restaurant through a test checkout, and development on
    # `production` would let a laptop register a real twelve-month mandate
    # against a real owner, which is the worse of the two.
    cashfree_mode: Literal["sandbox", "production"] = "sandbox"

    # ------------------------------------------------------------- payouts
    #
    # ⚠️ **A DIFFERENT CASHFREE PRODUCT, WITH ITS OWN CREDENTIALS.** Payments
    # collects from a diner; Payouts sends money to a restaurant's bank. They
    # share a vendor and nothing else: separate activation, separate client id
    # and secret, a separate host, and usually an IP allow-list the sending
    # server has to be registered in. Reusing `cashfree_app_id` here would fail
    # authentication at the transfer, with a batch already queued.
    #
    # Unset means payouts are INERT — batches still build and wait, because the
    # queue is useful on its own and a missing credential must not lose the
    # record of what is owed.
    cashfree_payout_client_id: str = ""
    cashfree_payout_client_secret: str = ""
    #: Same both-directions refusal `cashfree_mode` gets, for a worse reason:
    #: production credentials against the sandbox host quietly pay nobody, and
    #: sandbox credentials against production is a live transfer from a laptop.
    cashfree_payout_mode: Literal["sandbox", "production"] = "sandbox"

    #: ⚠️ THE SWITCH THAT LETS MONEY LEAVE AT ALL. Off by default and checked
    #: before a release, not before a build: a deployment with this false still
    #: computes what it owes, which is the report §138's argument says must
    #: never go dark.
    payouts_enabled: bool = False

    #: Hold a balance back until it is worth a transfer fee. ⚠️ DEFAULT ZERO,
    #: DELIBERATELY — a minimum withholds money a restaurant has earned, which
    #: is a commercial decision rather than an optimisation, and the default
    #: should never quietly make it.
    payout_minimum_paise: int = 0


    # Uber signs each callback with `X-Postmates-Signature`, an HMAC-SHA256 of
    # the raw body. Verified WHEN SET, in addition to the path token — never
    # instead of it. Unset means the path token is the whole check, which is
    # the Gupshup position and is stated rather than assumed.
    uber_webhook_secret: str = ""

    # What the router is willing to pay to avoid a failed delivery, and per
    # minute of waiting. Two costs in rupees rather than three weights nobody
    # will ever calibrate — `app/delivery/router.py` explains the arithmetic.
    delivery_failure_cost_paise: int = 20_000
    delivery_lateness_paise_per_minute: int = 300

    #: Which couriers may enter a fan-out at all, regardless of what
    #: `courier_accounts.enabled` says. README §73: Uber Direct comes out of
    #: rotation this way rather than by deletion — its adapter, its tests and
    #: any account row someone attached all survive, so putting it back is this
    #: one line and nothing else. Checked in `app/delivery/registry.py:build_courier`.
    #: ⚠️ `fake` IS NOT IN HERE, AND WAS. `FakeCourier` books nothing and
    #: reports success, so an order carrying it looks dispatched and no rider
    #: is coming — the one delivery failure a kitchen cannot see. It reached
    #: nothing without a `CourierAccount` row of its own, which made it one row
    #: of depth rather than a live hole; a default nobody sets is still the
    #: value production runs on, and this one was.
    #:
    #: Tests turn it on explicitly (`tests/conftest.py`), which is the right
    #: place for a fixture to live. `app/core/deployment.py:check_settings`
    #: refuses to boot production with it.
    #:
    #: ⚠️ **EMPTY, AND THAT IS THE WHOLE OF README §145.** Every courier is out
    #: of rotation: NOKVO Dine delivers in-house only. Pidge and Shadowfax are
    #: listed nowhere, so `build_courier` returns None for any account row that
    #: survives, the fan-out has nothing to fan out to, and `settled()` reports
    #: every bill as exact rather than "(estimated)".
    #:
    #: ⚠️ **PUTTING A NAME BACK HERE IS NOT SUFFICIENT TO RE-ENABLE COURIERS,
    #: AND IS DANGEROUS ON ITS OWN.** Migration `c81f4a27e6d3` set every
    #: restaurant to `self_delivery = true`, and a restaurant on its own rider
    #: ignores couriers entirely (`orders/service.py:611`) — so the only effect
    #: of a lone edit here is to start quoting third parties for kitchens that
    #: are not using them. Re-enabling means this line AND deciding, per
    #: restaurant, who delivers. §145 records what else would have to come back.
    delivery_providers_enabled: list[str] = []

    #: MEASURED 2026-09-10, and the guess it replaces was wrong.
    #:
    #: ⚠️ THE OLD VALUE — `https://pidge.in/login` — RETURNS 404. It carried a
    #: comment saying so ("a starting guess, not a measured URL the way every
    #: path in `app/delivery/pidge.py` was … confirm the real path before this
    #: ships"), and it shipped anyway: the console's "Top up on Pidge" button
    #: has been sending restaurants to a dead page. `pidge.in`'s own Login link
    #: points at `dashboard.pidge.in`, which answers 200.
    #:
    #: Pidge publishes no recharge API (README §73), so this only ever points a
    #: restaurant at their own dashboard to top up by hand.
    pidge_topup_url: str = "https://dashboard.pidge.in/"
    pidge_wallet_balance_path: str = ""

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

    # ------------------------------------------------------------- google
    #
    # README §76. NOKVO staff sign in with Google AND NOTHING ELSE; owners
    # never do — this section is unrelated to `whatsapp_*` /
    # `google_places_api_key` above.
    #
    # A standalone Google Cloud OAuth client, unlike Facebook: it needs no App
    # Review, and `http://localhost:3000` IS a valid authorized JavaScript
    # origin, so — unlike the Meta exchange (§39) — this is testable locally.
    google_client_id: str = ""
    google_client_secret: str = ""

    # ⚠️ HALF OF WHAT MAKES SOMEBODY STAFF, AND ONLY HALF. §76: an account
    # reaches the console when the address is on one of these domains AND an
    # ultraadmin entered it. The domain alone would hand the console to
    # everyone the organisation has ever hired; the allowlist alone would let a
    # mistyped `@gmail.com` address be redeemed by a stranger who happened to
    # own it. Neither is sufficient, which is why both are checked.
    #
    # ⚠️ CONSULTED WHEN PRIVILEGE IS GRANTED, NEVER WHEN IT IS EXERCISED.
    # `_google_account_for` checks this on the sign-in that BINDS a Google
    # subject and on no sign-in after it, so a typo here cannot lock out a
    # staff member who is already bound — the same rule §71.9 and §74.5 both
    # arrived at from lockouts of their own.
    #
    # A JSON list in the environment, like `cors_origins`:
    #     STAFF_EMAIL_DOMAINS=["nokvo.org"]
    # Empty refuses every new provisioning, which is the safe direction to
    # fail: nobody NEW gets in, everybody already bound still does.
    staff_email_domains: list[str] = ["nokvo.org"]

    # ------------------------------------------------ the data-exchange Flow
    #
    # ⚠️ THE PRIVATE HALF OF THE FLOW KEYPAIR, AND IT NEVER LEAVES THIS PROCESS.
    # Only the public half is uploaded to Meta, through
    # `POST /{phone_number_id}/whatsapp_business_encryption`. A PEM, newlines
    # and all — env vars carry them fine.
    #
    # Unset REFUSES every request rather than degrading. There is no meaningful
    # fallback for "we could not decrypt what you sent", and answering a health
    # check that should have failed would tell Meta the endpoint is live when
    # nothing it sends can be read.
    #
    # ⚠️ ROTATING IT IS TWO STEPS AND THE ORDER MATTERS: upload the new public
    # key FIRST, then swap this. Meta encrypts with whatever it last accepted,
    # so swapping this first makes every in-flight request undecryptable —
    # which surfaces as a 421 and a flow that will not open, with nothing in
    # the logs naming the cause. README §2's trap, in a new place.
    # ⚠️ NO LONGER READ BY ANYTHING, AND KEPT ONLY SO A DEPLOYMENT THAT STILL
    # SETS IT DOES NOT FAIL VALIDATION. The Flow keypair is per tenant now —
    # Meta registers the public key against a PHONE NUMBER and this platform
    # has one per restaurant, so a single process-wide key could only ever
    # serve one of them and served the one no tracker is sent from. The live
    # key lives in `whatsapp_accounts.credentials_encrypted`; see README §98.
    # Setting these changes nothing.
    flow_private_key: str = ""
    flow_private_key_passphrase: str = ""

    @field_validator("flow_private_key")
    @classmethod
    def _pem(cls, value: str) -> str:
        """Accept a PEM with real newlines OR with `\n` escapes.

        ⚠️ BOTH FORMS ARE IN THE WILD AND ONE OF THEM FAILS UNREADABLY. A PEM is
        multi-line, and the ordinary way to carry one in an environment variable
        is to escape the newlines — it is how Google service accounts, Firebase
        and most CI secret stores hand out private keys, and what anyone will do
        by reflex. Pydantic does not decode those escapes, so the value arrives
        as one long line and `cryptography` rejects it with

            ValueError: Unable to load PEM file ... Invalid symbol 92

        which names neither the setting nor the cause. Escape 92 is a backslash;
        nothing in that message says so.

        Normalising here means the failure cannot happen, rather than being
        documented somewhere the person hitting it will not be reading.
        """
        if "\\n" in value and "BEGIN" in value:
            return value.replace("\\n", "\n")
        return value

    # The approved utility template a DELIVERY RIDER's link is sent with.
    #
    # SENT FROM NOKVO'S OWN NUMBER FOR EVERY RESTAURANT, deliberately, and not
    # from the restaurant's — which is the opposite of what
    # `app/identity/sender.py` settled on for sign-in codes, so the difference
    # is worth stating. A sign-in code falls back to the restaurant's number
    # because an owner whose connection is broken cannot receive a code sent
    # through it. A rider has no such circularity, and the argument the sender
    # chain gave up on holds here in full: ONE sender is ONE template, instead
    # of a template needing approval on every WABA the platform ever onboards.
    # A rider working two restaurants also sees one consistent sender.
    #
    # Unset REFUSES to send rather than falling back to free-form text, for
    # `whatsapp_login_template`'s reason directly above: a rider has never
    # messaged NOKVO, so the 24-hour window is shut, and text would deliver for
    # nobody while looking like it worked.
    #
    # ⚠️ AN APPROVED TEMPLATE IS NOT ENOUGH ON ITS OWN. Whatever
    # `platform_phone_number_id` points at must also be able to message the
    # rider. Today that is a Meta TEST number, and a test number may only
    # message a handful of pre-registered recipients — so this path is correct
    # and still capped until a production number clears review. The console's
    # "Send to rider" button is the fallback that keeps kitchens working
    # meanwhile. See `app/identity/sender.py` and README §57.
    self_delivery_template: str = ""
    self_delivery_template_language: str = "en"

    # The approved utility template a LOW WALLET warning is sent with.
    #
    # Same sender and same ceiling as `self_delivery_template` above: NOKVO's
    # own number for every restaurant, one template rather than one per WABA,
    # and still capped by whatever `platform_phone_number_id` points at. Unset
    # REFUSES to send — an owner has not messaged NOKVO, so the 24-hour window
    # is shut and free-form text would reach nobody while looking like it
    # worked.
    #
    # ⚠️ THE CONSOLE BANNER IS NOT GATED ON THIS. A restaurant whose wallet is
    # running out sees it the moment they open the orders board, whether or not
    # a template exists — which is what makes this setting an improvement
    # rather than a prerequisite.
    wallet_low_template: str = ""
    wallet_low_template_language: str = "en"

    # NOKVO'S OWN WhatsApp number: the PREFERRED sender for sign-in codes.
    #
    # Preferred, not required, and that word changed on 2026-08-28. Sending
    # from NOKVO's own number is still the right default — an owner whose own
    # WhatsApp connection is broken cannot receive a code sent from it, which
    # is a circular dependency that only bites on the worst day, and one sender
    # means one template rather than one per restaurant.
    #
    # But the design assumed a number NOKVO owns and Meta has approved, and for
    # the whole of this product's life so far no such number has existed. What
    # was configured here instead was a Meta TEST number, +1 555-484-4639,
    # permanently stuck at `name_status: PENDING_REVIEW` — so every sign-in
    # code since the flow was written was refused with error 131037 and no
    # owner has ever received one. See `app/identity/sender.py`, which now
    # falls back to the restaurant's own connected number rather than giving up.
    #
    # THE ONE PROPERTY THIS ID MUST HAVE, AND THE ONLY WAY TO KNOW IT:
    #
    #     GET /v23.0/<PLATFORM_PHONE_NUMBER_ID>?fields=display_phone_number,name_status
    #       -> {"name_status": "APPROVED"}          can send
    #          {"name_status": "AVAILABLE_WITHOUT_REVIEW"}   can send
    #          anything else — PENDING_REVIEW, DECLINED, NONE — cannot, ever,
    #          and every send returns 131037 with no other symptom.
    #
    # Nothing checks this at startup on purpose: a network call on boot that
    # can fail is a worse failure than the one it detects, and the sender chain
    # already treats 131037 as "this number is dead, try the next". What the
    # chain cannot do is invent a second number, which is exactly the state
    # 2026-08-28 was in. Check the field by hand when setting this, and note
    # that a display name under review CANNOT be edited back — Meta answers
    # 2015347 — so a number that enters PENDING_REVIEW without approval is
    # spent. Pick a different one.
    #
    # A META TEST NUMBER CAN ONLY REACH ITS ALLOW LIST — up to five recipients
    # added by hand in the App Dashboard's API Setup panel. Sign-in therefore
    # works for the developers on that list and silently does not for a real
    # restaurant owner, which reads exactly like the 131037 outage from the
    # outside. A test number here is a development convenience, never a
    # deployment.
    #
    # UNSET IS FINE. It means "NOKVO has no number of its own yet", which is
    # the truth, and the fallback carries sign-in until it stops being.
    platform_phone_number_id: str = ""

    # NOKVO's own number in E.164 digits, for a `wa.me` link a diner can tap.
    #
    # SEPARATE FROM `platform_phone_number_id`, which is Meta's opaque id and is
    # not a phone number — you cannot build a link out of it. Unset falls back
    # to the web surface rather than printing an id at somebody.
    platform_display_number: str = ""
    platform_access_token: str = ""

    # The template NOKVO's own number invites a new rider to install the
    # Android app with. Separate from `self_delivery_template`, which is the
    # per-delivery handover and whose body parameters are order-specific.
    #
    # UNSET IS A SUPPORTED STATE: no invite is sent, riders keep the web page,
    # and `diagnose riders` says so. Shipping the app ahead of the template
    # changes nothing for anyone.
    rider_app_template: str = ""
    rider_app_template_language: str = "en"

    # The template that tells a restaurant owner an order is sitting
    # unaccepted. README §165.
    #
    # ⚠️ THE ONLY LAYER THAT REACHES A POCKETED PHONE. The console's chime needs
    # the tab open and the screen on; Web Push needs the console installed to a
    # home screen on iOS. A WhatsApp message reaches a locked phone on any
    # handset, which is where an owner's phone actually is.
    new_order_template: str = ""
    new_order_template_language: str = "en"

    # ⚠️ A GRACE PERIOD, BECAUSE THIS IS A BACKSTOP AND NOT A RECEIPT. A kitchen
    # watching the board accepts in seconds and must never be messaged; alerting
    # on every order would cost a conversation each and train an owner to ignore
    # the one that matters. Only an order still unaccepted after this is worth
    # interrupting somebody for.
    #
    # Ninety seconds: longer than it takes to glance at a board that is already
    # chiming, shorter than a diner's patience.
    owner_alert_after_seconds: int = 90

    # The WhatsApp Business Account behind `platform_phone_number_id`. Needed
    # only to CREATE a template; sending needs the phone number id alone.
    #
    # ⚠️ DISCOVERABLE, AND LEFT UNSET ON PURPOSE. `app/messaging/platform_templates.py`
    # reads it off the platform token's own granular scopes, so there is no
    # fourth Meta identifier to keep in step with the other three. Set it only
    # to override that.
    platform_waba_id: str = ""

    # ⚠️ HOW LONG A DINER'S ORDER-HISTORY LINK LIVES.
    #
    # That link is a bearer credential to EVERY order the phone number has ever
    # placed, across every restaurant — a wider disclosure than `/t/<token>`,
    # which opens exactly one order. It is signed rather than stored (see
    # `app/platform_bot/links.py`), so there is no row to revoke; a short life
    # is what stands in for revocation, and a forwarded screenshot ages out.
    #
    # An hour is a reading session, not a bookmark. A diner who comes back
    # taps the button again and gets a fresh one, which costs them nothing.
    platform_history_ttl_minutes: int = 60

    # WHICH COUNTRY A BARE NATIONAL NUMBER BELONGS TO. See
    # `app/identity/phone.py` — a ten-digit number is ambiguous in principle
    # and Indian in practice, the same assumption `admission.py` makes with
    # Asia/Kolkata and the price columns make with paise. Held here so the
    # first non-Indian deployment is a setting rather than an excavation.
    default_country_code: str = "91"

    # Google Places (New), for turning what a diner types into a place with
    # coordinates — which is what makes a delivery-radius check possible at all.
    #
    # UNSET IS A SUPPORTED STATE, not a broken one. `app/chat/places.py` treats
    # a missing key exactly as it treats "Google found nothing": the address is
    # stored verbatim, no coordinates, no radius check, order placed. That is
    # the behaviour every order had before this existed, so shipping the feature
    # ahead of the key changes nothing for anyone.
    #
    # Server-side key. Restrict it by IP to the backend's egress and by API to
    # Places — a key that leaks from a browser build is a key that bills you.
    google_places_api_key: str = ""

    # The Maps JavaScript API key the DINER'S BROWSER loads the tracking map
    # with. Read by `GET /api/track/map-config` and by nothing else.
    #
    # ⚠️ THIS MUST BE A SECOND, DIFFERENT KEY FROM `google_places_api_key`, and
    # that is the whole reason it is a separate setting rather than a reuse.
    # This one is PUBLIC by construction: a Maps JS key is fetched by every
    # viewer of every tracking link and is visible in the page, which is how the
    # API is designed to work. The Places key above is restricted by IP to the
    # backend's egress; handing that same string to a browser makes the IP
    # restriction meaningless and puts Places billing behind a public URL.
    #
    # Restrict this one in Google Cloud Console by:
    #   * Application restriction — HTTP referrers, the deployment's own hosts
    #     (`https://dine.nokvo.org/*` and any preview domain). This is what
    #     stops somebody else's site spending the quota.
    #   * API restriction — Maps JavaScript API ONLY. Not Places, not Geocoding,
    #     not Static Maps: a referrer-restricted key is still a key, and it
    #     should be able to draw a map and do nothing else.
    #
    # UNSET IS A SUPPORTED STATE. The page falls back to the server-proxied
    # static basemap (`GET /api/track/order/{token}/map.png`), which needs no
    # browser key at all because the credential never leaves the server. That
    # is the behaviour every tracking link had before this existed, so shipping
    # ahead of the key changes nothing for anyone — the map is simply a picture
    # rather than something you can pan.
    google_maps_browser_key: str = ""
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
    # ⚠️ ON SINCE 2026-09-01. Consent is now taken at checkout, on the address
    # screen of the cart Flow, beside the terms and privacy policy — README §62.
    # Before that this was False and the prompt was never sent anywhere, so
    # `shares_across_restaurants` was False for every diner and the widening
    # clause in `profile_for` never fired: the read path was on paper only.
    #
    # ⚠️ THIS GATES THE CROSS-RESTAURANT READ, NOT THE WRITES. Signals and edges
    # have always been recorded; this is what lets a taste formed at one
    # restaurant reach another. Turning it off again stops the sharing and keeps
    # the data.
    taste_graph_enabled: bool = True
    # ------------------------------------------------- restaurant-side analytics
    #
    # ⚠️ A SEPARATE SWITCH FROM `taste_graph_enabled`, AND THE SEPARATION IS THE
    # POINT. That one gates the CROSS-RESTAURANT read path and is blocked on the
    # App Review privacy policy (README §26). This reads only a restaurant's own
    # evidence — `diner_taste_edges.source_restaurant_id == rid` — which
    # `app/taste/consent.py:6-16` places in the tier needing no extra consent.
    #
    # Two different permissions. Sharing a flag would mean one of them was
    # eventually flipped for the other's reason.
    taste_analytics_enabled: bool = False

    # Where the terms and privacy policy live, linked from the checkout Flow.
    #
    # ⚠️ THE POLICY IS THE AGREEMENT. §26 makes the consent TEXT the contract —
    # "changing what is shared means changing this AND bumping
    # `CONSENT_VERSION`" — and moving the ask to checkout moves that burden onto
    # this document. It must describe cross-restaurant preference sharing, or
    # the tick beside it means nothing.
    #
    # ⚠️ NOW SATISFIED, AND THIS IS THE DOCUMENT THAT SATISFIES IT.
    # `app/legal/customer-privacy/v1.md` describes cross-restaurant preference
    # sharing in the terms the tick relies on — the two tiers, what crosses
    # ("prefers mild") and what never does (orders, spend, where they ate), and
    # FORGET ME. Section 5 of it exists for this requirement specifically.
    #
    # The default is a PATH, not an absolute URL, resolved against
    # `public_base_url` by `policy_link()` below — so a deployment cannot
    # accidentally send diners to another environment's policy, which is what a
    # hardcoded https:// default would eventually do.
    policy_url: str = "/legal"

    # ⚠️ HOW MANY DINERS MUST STAND BEHIND A FIGURE BEFORE IT IS SHOWN.
    #
    # A restaurant with four diners looking at "your diners' taste profile" is
    # reading roughly one person's file. §26 writes down k>=20 for a Phase-2
    # recommendation reaching a STRANGER, which is a stronger disclosure than a
    # count over one's own customers — so this is lower, but it is not one.
    #
    # Suppresses the FIGURE, not the page: a new restaurant still sees its menu
    # coverage and its dish map, and the demand column fills in as it earns it.
    taste_analytics_min_cohort: int = 5

    # How far back an expressed taste still counts.
    #
    # ⚠️ THIS REPLACES DECAY RATHER THAN APPROXIMATING IT. `profile_for` scores
    # one diner with `weight * 0.5^(age_days/90)` at read time and stores
    # nothing; an aggregate cannot reproduce that without either dialect-specific
    # SQL or fetching every row. A window is exact, portable and indexed — and
    # the aggregate is answering a different question anyway. See
    # `app/taste/analytics.py`.
    taste_window_days: int = 180

    # Budget for the profile lookup on a diner's WhatsApp turn. Two indexed
    # queries; anything approaching this means something is wrong, and the
    # right response is a normal reply rather than a late personalised one.
    taste_profile_timeout_ms: int = 300

    # ------------------------------------------------------------ marketplace
    #
    # ⚠️ HOW FAR A RECOMMENDATION MAY REACH. Every rail on `/dine` that the page
    # calls a pick is capped by this, and so is the bot's own card list — a
    # kitchen the model names is a recommendation too.
    #
    # ⚠️ THE TARGET IS 2.0 AND THE LAUNCH VALUE IS NOT. Measured against the 12
    # fixture kitchens, from a random point in the city: at 2 km, 40.6% of
    # points see NOTHING and only 17.1% see two kitchens or more. At 3 km those
    # are 17.1% and 57.7%. Below launch density a 2 km cap reads as an empty
    # product rather than an honest one, so this starts at 3 and tightens to 2
    # once real coverage supports it. One settings change; see README §64.
    discovery_radius_km: float = 3.0

    # Where BROWSING stops. Kitchens between the cap above and this appear under
    # their own "a bit further" heading and are never called a pick — the
    # distinction the radius rule actually protects. Beyond it they are shown as
    # "further afield" with no ranking claim at all.
    discovery_browse_km: float = 6.0

    # ⚠️ THE PLATFORM BOT'S OWN RADIUS, AND IT IS NOT `discovery_radius_km`.
    # The web surface tightens to 2.0 as coverage grows (README §64); the
    # WhatsApp front door is a different bargain. A diner there has spent a
    # message and shared a live pin to get an answer, so an empty reply costs
    # them more than a slightly wider one does. 5 km is the brief's upper
    # bound, chosen because the message that comes back has to be worth the
    # location they just handed over.
    platform_radius_km: float = 5.0

    # ⚠️ HOW LONG THE FRONT DOOR MAY REMEMBER A DINER, AND THE ONLY SWITCH
    # THAT TURNS THAT MEMORY OFF IS `REDIS_URL`. `app/platform_bot/memory.py`
    # holds a pin and a craving for this long so the two halves of one question
    # — text carries no location, a pin carries no text — can be paired. With
    # `REDIS_URL` unset there is no store and the bot is stateless, which is
    # what it was before 2026-09-22 and remains a supported configuration.
    #
    # Ten minutes is how long a diner plausibly takes to read eight kitchens
    # and decide, re-armed on every message so it measures silence rather than
    # conversation length. Long enough to be useful twice, short enough that
    # nobody's location is sitting in a cache an hour after they asked.
    platform_memory_ttl_seconds: int = 600

    # ⚠️ HOW FAR THE PAGE LOOKS AT ALL, and it must be WIDER than the browse
    # band above or the last rail lies. Candidates are found with a bounding
    # box, and a box is bigger than the circle inside it — so a box drawn at
    # `discovery_browse_km` admits a scatter of kitchens past that distance
    # through its corners and nothing else. The "further afield" rail would then
    # show whichever kitchens happened to fall in a corner, presented as if it
    # were the rest of the city. A city's width, so the rail means what it says.
    discovery_reach_km: float = 25.0

    # ⚠️ A BOUNDED, EXPIRING LIFT. A restaurant this new is guaranteed a slot on
    # one rail so it is discoverable in its first weeks rather than starting at
    # the bottom forever. Self-terminating on purpose: a boost that never
    # expires is exactly the permanent thumb on the scale §64 removes.
    discovery_new_days: int = 30

    # How many kitchens a rail carries before "see all".
    discovery_rail_size: int = 8

    # ⚠️ POPULARITY IS BUCKETED, NEVER SORTED, and this is only the window it is
    # counted over. Ranking a rail by raw order volume is the rich-get-richer
    # dynamic the rest of the ranking exists to remove; three coarse buckets and
    # a seeded rotation inside each keeps it a signal rather than a ratchet.
    discovery_popular_window_days: int = 30

    @property
    def secret_key_is_ephemeral(self) -> bool:
        return not self.secret_key


settings = Settings()

if settings.secret_key_is_ephemeral:
    settings.secret_key = secrets.token_urlsafe(48)
