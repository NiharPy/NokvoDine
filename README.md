# NOKVO Dine

WhatsApp AI food concierge: a central discovery bot plus a private AI ordering
agent per restaurant. Built by **NOKVO AI LLP** (Hyderabad, Telangana).

This file is the project's context document. **Every decision, constraint, and
piece of state that a future contributor — human or agent — would otherwise have
to rediscover belongs here.** Update it in the same change that makes the
decision, not afterwards.

---

## 1. Status

| Thing | Value |
|---|---|
| Working directory | `~/Desktop/NokvoDine` |
| Version control | **Not a git repo yet** — see [§12](#12-open-decisions) |
| Meta App Review | **`APPROVED`** — submitted 2026-08-16, completed **2026-08-26** ([§81](#81-the-bot-snooze-was-never-going-to-fire-2026-09-04)) |
| Stack | FastAPI (backend) + Next.js / AI SDK (frontend) — see [§3](#3-stack) |
| Building first | Restaurant / merchant console — see [§7](#7-first-build-restaurant-console) |
| Runtime present | Python 3.13.5, Node v20.20.2, npm 10.8.2 |
| Production database | DigitalOcean Managed PostgreSQL `nokvo-pg`, database `nokvo_prod`, over the private network. Azure's `nokvo-dine-pg-test` is a separate test database. |
| Azure | Key Vault and the test database live in `rg-nokvo-dine-test` — see [§14](#14-azure) |
| Production secrets | Add or edit values in Key Vault; deploys discover new secrets tagged `nokvo-environment=production` and update the server's `.env.prod` automatically. Requires list/read/set permissions; see [the current secrets guide](infra/README-secrets.md). |

### Meta platform identifiers

| Item | ID |
|---|---|
| NOKVO Dine app (Tech Provider) | `1380264684311808` |
| Legacy `Nokvo` app (Meta Ads / lead sources for NOKVO One) | `1536096434787558` |
| Business portfolio | `2294520288050384` |
| Test WABA | `1883338595976435` |
| Test phone number ID | `1342343178954784` |

The two apps are **deliberately split** so an ads-side problem on the legacy app
can never threaten the WhatsApp integration.

Submitted for App Review: `whatsapp_business_messaging` and
`whatsapp_business_management`, both Advanced. Business verification has already
passed. `catalog_management` was deliberately dropped — no catalog code exists,
so its screencast requirement was unsatisfiable.

After approval, **Access Verification** lifts Embedded Signup from 10 to 200 new
restaurants per rolling 7 days. Past 200/week requires Meta Business Partner
status.

---

## 2. Traps that have already cost real hours

All three are recorded here because they cost hours once and will again.

1. **Registering a webhook callback URL and subscribing the WABA are separate
   steps.** Webhooks silently failed because the WABA was subscribed to Meta's
   own `WA DevX Webhook Events 1P App` rather than to NOKVO Dine. The fix is
   `POST /{waba-id}/subscribed_apps`. Saving the callback URL in the dashboard
   is not enough, and neither is ticking the `messages` field.

2. **The `devtools_app_review` MCP surface is unreliable.** It has reported
   `api_precheck: false` while the dashboard showed the calls registered fine,
   and it claims "previous submission in review" on apps with no history.
   Always verify against the dashboard before concluding something is missing.

3. **The classifier prompt is 6,760 tokens, and it is most of the bill.** The
   v5 inversion ([§20](#20-intent-router-v5--the-taxonomy-was-never-explained-to-the-model-2026-08-17))
   was justified on accuracy and on nano's 5,000-unit quota. Quota is a rate
   limit, not a budget, and the cost was never checked. `SYSTEM_PROMPT` is
   ~2,900 tokens and `FEWSHOT` adds ~3,900 more across 55 pairs — that second
   half is the one that gets missed, because it is easy to measure the prompt
   constant, see ~2,900, and stop. Read live `usage.prompt_tokens` instead;
   both estimates made by reading the file came in low.

   Prompt caching on Azure is **automatic** for any prefix over 1,024 tokens, so
   there was never a switch to turn on — which is exactly why nobody verified
   it. The `usage` object was read nowhere, so an edit to `SYSTEM_PROMPT` or
   `FEWSHOT`, a deployment swap, or traffic thin enough that the cache expires
   between messages would drop the hit rate to zero with no symptom but the
   invoice. `LLMClassifier._log_cache` now logs `prompt=N cached=N (N%)` at INFO
   on every call.

   **Measured live against `gpt-5-4-nano`, 2026-08-19:** first call
   `prompt=6759 cached=0`, second `prompt=6760 cached=6400` — a **95% hit
   rate**, rising to **98%** with `prompt_cache_key` set. `api_version`
   `2024-12-01-preview` does return `prompt_tokens_details`; no bump needed.

   Two request fields are set in `routing.json`, both config-gated because the
   gpt-5 family answers an unsupported parameter with a hard 400 — and with
   `on_classifier_failure: max_capability` a 400 escalates *every* message to
   the strongest model, raising the bill rather than lowering it. Both were held
   at `null` until a live call proved them accepted.

   * **`prompt_cache_retention: "24h"`** — the one that actually matters here.
     The default `in_memory` policy is cleared "within 5 to 10 minutes of
     inactivity" and always inside an hour. Our traffic is precisely the shape
     that punishes: one message at a time, spread thin across restaurants, long
     gaps between. Extended retention holds the prefix for up to 24 hours and
     Azure **prices both policies identically**, so there is no trade to weigh.
     gpt-5.4 is on the supported list. Tested 2026-08-19: accepted, HTTP 200.
   * **`prompt_cache_key: "nokvo-intent-router"`** — accepted (HTTP 200), but
     Microsoft documents it for **gpt-5.6 and later** and this is gpt-5.4. Treat
     it as harmless rather than effective; there is no evidence it does anything
     on this model. **It also does not scale as one fixed value:** past roughly
     **15 requests/minute** on the same prefix+key combination Azure starts
     missing the cache deliberately, and the documented fix is to spread traffic
     across several keys. Partition it (by restaurant, say) before volume gets
     there, or it will start *causing* misses.

   Editing `SYSTEM_PROMPT` or `FEWSHOT` invalidates the cache by itself, so
   expect the hit rate to fall to zero on such a deploy and recover within
   minutes. Cache *writes* are free on models before gpt-5.6. Hit sizes land on
   128-token boundaries (6,400 or 6,656 out of 6,760) — rounding, not partial
   failure.

   **Caching does not degrade answers and does not change latency.** It caches
   the prefix computation, not the response; every call still runs full
   inference. Measured 2026-08-19 over a shared connection with alternating
   order, n=10 per arm: cache hit 1,814 ms mean, forced miss 1,830 ms — a 16 ms
   gap against a 226–349 ms standard deviation. Latency here is dominated by
   generation, not prefill. An earlier n=6 run suggested caching was 21%
   *slower*; that was an artifact of opening a new TLS connection per call and
   always running the warm arm first. **Do not confuse this with the router's
   `embedding_cache` tier** — that one *is* a semantic response cache and does
   affect answer quality, which is what the 2026-08-17 inversion
   ([§20](#20-intent-router-v5--the-taxonomy-was-never-explained-to-the-model-2026-08-17))
   was about.

   **The discount is 90%.** Cached input on gpt-5.4-nano bills at **$0.02/M**
   against $0.20/M standard. Microsoft's docs say only "a discount on input
   token pricing" without naming it; the figure is on the rate card. That puts
   the ₹5-per-order fee in the black — break-even falls to **32%**
   discovery-to-order conversion and it earns **₹0.81/order** at 40%, against a
   99% break-even and −₹4.57 uncached. At 1,000 restaurants averaging 300
   orders/month that is **₹9.29 cr/yr profit**. Full model in the
   unit-economics artifact.

---

## 3. Stack

**Backend: FastAPI.** The main framework for this project. All new server-side
work — HTTP APIs, webhooks, streaming endpoints, background tasks — is FastAPI,
with Pydantic v2 models at every boundary and Uvicorn as the ASGI server.

**Frontend: Next.js (App Router, TypeScript) + Vercel AI SDK v5 + Tailwind CSS +
shadcn/ui.** Scaffolded on **Next.js 16.3.1, React 19.2, Tailwind 4**.

⚠️ Next 16 ships an `AGENTS.md` warning that its APIs differ from what a model
was trained on, and bundles version-matched docs at
`frontend/node_modules/next/dist/docs/`. **Read those before writing Next code**
rather than working from memory.

### Why this frontend

The requirement is *generative UI* — the model doesn't just return prose, it
returns structured tool results that render as real interactive components (a
menu card, a cart, a live order tracker) instead of a wall of text. That rules
out Streamlit and Gradio, which can stream tokens but can't map tool calls onto
a component tree.

Next.js + AI SDK was chosen because:

- **The AI SDK is purpose-built for this.** `useChat` consumes a typed message
  stream where each tool invocation carries a name and JSON args, so the client
  can `switch` on the tool name and mount the matching React component while the
  response is still streaming.
- **It does not require a JS backend.** The AI SDK UI layer speaks a documented
  SSE data-stream protocol. FastAPI emits that protocol directly, so the model
  calls, tool execution, and all business logic stay in Python. Next.js is a
  rendering client, not a second backend.
- **The component vocabulary already exists.** shadcn/ui gives accessible
  primitives to build MenuCard, CartSummary, OrderTracker, SpicePicker against —
  the same conversational surfaces the WhatsApp agent already produces as
  interactive lists and reply buttons.
- **It matches what WhatsApp already forces us to do.** The agent's replies are
  already structured (`kind: "text" | "list" | "buttons"`). Generative UI on the
  web is the same discipline with a richer renderer.

Rejected alternatives, so they don't get re-litigated: **Streamlit/Gradio** (no
real generative UI, weak for a customer-facing product); **plain React + Vite**
(workable, but we'd rebuild the streaming/routing layer Next gives free);
**Next.js API routes as the backend** (violates the FastAPI-is-the-backend rule
and would split business logic across two languages).

### The one rule that keeps this coherent

**Business logic lives in FastAPI. Next.js renders.** No pricing, no cart
mutation, no order state in the frontend. If the web client and the WhatsApp
agent ever disagree about a total, the architecture is wrong.

---

## 4. What exists today

A **working** WhatsApp restaurant ordering agent, built 2026-08-16 to produce
the Meta App Review screencast. It is not a mockup — a reviewer watching the
recording is watching real software handle real WhatsApp messages.

| File | Role |
|---|---|
| `webhook.py` | HTTP server, Meta webhook verification, dispatch to the agent |
| `agent.py` | Conversation state, cart, deterministic pricing, opt-out |
| `whatsapp_api.py` | Cloud API client — text, interactive lists, reply buttons |
| `model_router.py` | `ModelRouter → QwenProvider` seam; optional |
| `menu.json` | Demo restaurant: Spice Route Kitchen, Banjara Hills |
| `verify_whatsapp.py` | End-to-end check of the real webhook — signed Meta payloads, asserts Postgres |
| `send.sh` | Bare cURL send, kept as the minimal fallback demo |
| `start.sh` | Loads `.env`, runs `webhook.py` |
| `RUNBOOK.md` | Screencast recording script and Meta setup walkthrough |

**Python standard library only, deliberately.** Nothing can fail to install
mid-recording. This constraint applies *to this code, during App Review only* —
it is not the project's direction. See [§6](#6-migration-to-fastapi).

---

## 5. Invariants — do not break these

These are load-bearing. They survive the FastAPI migration unchanged.

**Money is integer paise. Never floats.** Prices, GST, delivery fees, minimum
order checks, and totals are integer arithmetic in `agent.py`. `rupees()`
formats for display only.

**The model never touches money.** `model_router.py` classifies intent and
nothing else. Prices, cart totals, taxes, availability, and order creation are
deterministic code. This is stated in the App Review submission, so it is a
compliance commitment, not just a design preference.

**The model is behind a seam and is optional.** Nothing outside
`model_router.py` imports a model SDK or names a model. `understand()` returns a
normalized intent dict or `None`; on `None` the agent falls back to deterministic
keyword matching and keeps taking orders. With `QWEN_API_KEY` unset the whole
system works offline — **this is the configuration to use on camera.** Qwen is
reached over an OpenAI-compatible endpoint, so DashScope, OpenRouter, or a
self-hosted vLLM all work by changing `QWEN_BASE_URL` alone.

**Inbound webhooks are deduplicated by message ID.** Meta retries any delivery
it doesn't get a fast 200 for. `webhook.py` acks *first*, then processes, and
drops IDs it has already handled. Without this, one retry means duplicate
replies and duplicate cart lines.

**Signatures are verified when a secret is set.** With `WHATSAPP_APP_SECRET`
configured, every payload is checked against `X-Hub-Signature-256`.

**Opt-out is genuinely honoured.** `STOP` adds the sender to `OPTED_OUT` and no
further messages are sent. This is explicitly demonstrated in the screencast
because it is what App Review is actually assessing.

---

## 6. Migration to FastAPI

The direction is FastAPI everywhere. The sequencing matters:

**While App Review is `PENDING`, `webhook.py` stays as it is.** It is the exact
code path a reviewer may re-test, and the stdlib-only property is what makes it
un-break-able mid-recording. Build the FastAPI service *alongside* it.

Planned shape:

```
backend/
  app/
    main.py              # FastAPI app, lifespan, CORS, router mounting
    api/
      webhooks.py        # GET/POST /webhook — Meta verification + inbound
      chat.py            # POST /chat — SSE stream in AI SDK protocol
      restaurants.py     # menu CRUD, onboarding
      orders.py          # order lifecycle
    core/
      config.py          # pydantic-settings, replaces raw os.environ reads
      security.py        # X-Hub-Signature-256 verification
    domain/
      money.py           # paise arithmetic, ported from agent.py
      cart.py
      agent.py           # conversation state machine
    integrations/
      whatsapp.py        # Cloud API client (httpx, async)
      model_router.py    # unchanged seam
    schemas/             # Pydantic v2 request/response models
frontend/
  app/                   # Next.js App Router
  components/
    generative/          # MenuCard, CartSummary, OrderTracker, SpicePicker
```

Order of work:

1. Stand up `backend/` with FastAPI, port `agent.py` and `whatsapp_api.py`
   behind the same interfaces. `verify_whatsapp.py` is the regression check.
2. Add `POST /chat` streaming in the AI SDK protocol; build the Next.js client
   against it. This is a new surface — it cannot regress WhatsApp.
3. **Only after App Review is approved**, cut the Meta webhook over from
   `webhook.py` to the FastAPI route, and verify with a real inbound message
   before deleting anything.

Dependency management: `pip3` here is Homebrew's, so backend work needs a venv
(`python3 -m venv .venv`). `uv` is not installed; install it or stick to
`venv` + `requirements.txt`.

---

## 7. First build: restaurant console

Decided **2026-08-17**. The first frontend surface is the restaurant/merchant
console — what Tech Provider status actually unlocks. Restaurants onboard
themselves, manage their own menu, and watch orders arrive live.

### ⚠️ The headline feature is gated on the pending review

**Embedded Signup requires Advanced `whatsapp_business_management`, which is
exactly what is `PENDING`.** Self-serve onboarding can be built against the test
WABA but cannot be exercised by real restaurants until approval lands. Plan the
work so that approval unblocks a switch, not a scramble: menu management, auth,
orders, and the copilot are all unblocked and are where the time should go now.

### Surfaces

| Surface | What it does | Blocked? |
|---|---|---|
| Auth | Merchant login, restaurant scoping | No |
| Menu management | CRUD over what is currently `menu.json` | No |
| Agent config | Greeting, hours, delivery area/fee, min order, FAQ answers — per restaurant | No |
| Live orders | Incoming order feed, status transitions | No |
| Onboarding | Meta Embedded Signup → token exchange → phone registration → WABA subscribe | **Yes — needs approval** |

### Where the generative UI actually lives

A console is mostly CRUD, and CRUD alone would not justify the AI SDK. The AI
surface is a **merchant copilot** in the console, where the model's tool calls
render as real editable components:

- *"add a paneer roll at 240, veg, medium spice"* → a `MenuItemEditor` mounts
  prefilled, the merchant confirms or edits. The model proposes; it never writes.
- *"how did we do this week"* → a chart component with real order data.
- *"what are diners asking for that we don't have"* → a ranked list built from
  unmatched `dish_query` values the agent logged.

This is the same discipline as the WhatsApp agent: **the model proposes
structure, deterministic Python commits it.** Prices the copilot suggests are
draft values in a form until the merchant saves — they never reach the database
straight from a model.

### Onboarding must not repeat the §2 trap

The Embedded Signup handler has to do all of these, in order, and the third is
the one that silently gets skipped:

1. Exchange the `code` from `FB.login` for a business access token.
2. Register the phone number (`POST /{phone-number-id}/register`).
3. **`POST /{waba-id}/subscribed_apps`** — subscribe the WABA to NOKVO Dine.
4. Persist `waba_id` + `phone_number_id` so inbound webhooks can resolve a tenant.

Step 3 is the trap from [§2](#2-two-traps-that-have-already-cost-real-hours).
Write it as an explicit, asserted step with a verification read-back, not a
fire-and-forget call.

### Decided: persistence

**Postgres 16 + SQLAlchemy 2.0 (async) + Alembic.** Money columns are
`BigInteger` paise — the invariant from [§5](#5-invariants--do-not-break-these)
reaches into the schema. SQLite is not enough once concurrent order writes and a
hosted deploy are involved.

### Decided: multi-tenancy

**Single database, shared schema, row-level `restaurant_id` scoping.** The
tenant resolves from `phone_number_id` on the WhatsApp side and from the session
on the console side. Schema-per-tenant is premature at a 200-restaurants-per-week
ceiling.

Every tenant-scoped query goes through a helper that takes `restaurant_id` — no
ad-hoc `session.query(MenuItem).all()` anywhere. A cross-tenant menu leak is the
failure mode that would end the Tech Provider relationship.

### Data model sketch

| Table | Notes |
|---|---|
| `restaurants` | name, cuisine, hours, delivery_area, `delivery_fee_paise`, tax_rate, `min_order_paise`, prep_time_minutes |
| `whatsapp_accounts` | restaurant_id, waba_id, phone_number_id, **access token (encrypted at rest)**, subscribed_at |
| `menu_categories` | restaurant_id, title, sort_order |
| `menu_items` | category_id, name, `price_paise`, veg, spice, popular, description, customizable[], available |
| `diners` | wa_id, name, `opted_out_at` |
| `sessions` | diner_id, restaurant_id, cart, state — replaces the in-process `SESSIONS` dict |
| `orders` | restaurant_id, diner_id, item snapshot, subtotal/tax/delivery/total in paise, status, created_at |
| `users` | console login, restaurant_id, role |

Order rows store an **item snapshot**, not live foreign keys — a menu price
edited next week must not retroactively change last week's bill.

### Decided: console auth

**Email + password, argon2 hashing, session JWT in an httpOnly cookie.** Not
Facebook Login — tying console access to it would drag another permission into
an App Review that is already pending. Revisit after approval.

### Phasing

| Phase | Work | Gated on approval? |
|---|---|---|
| P0 | `backend/` scaffold, Postgres, models, Alembic, seed from `menu.json`, port the `agent.py` domain logic. `verify_whatsapp.py` must stay green. | No |
| P0.5 | **Auth — done, see [§8](#8-auth-built-2026-08-17)** | No |
| P1 | Next.js shell, auth, menu CRUD, the copilot | No |
| P2 | Embedded Signup, token exchange, WABA subscribe, per-tenant webhook routing | ~~Yes~~ — **done 2026-08-21 through Gupshup**, see [§36](#36-gupshup-as-an-interim-bsp-behind-a-provider-seam-2026-08-21). Approval now gates only the move to NOKVO's own app. |
| P3 | Live order feed and lifecycle | No |
| P4 | Cut the Meta webhook from `webhook.py` to FastAPI | **Yes** |

`verify_whatsapp.py` staying green through P0 is the regression check that the port
didn't change agent behaviour. Don't skip it.

---

## 8. Auth (built 2026-08-17)

Basic name + password signup and login. Deliberately small — no email, no
password reset, no roles, no restaurant scoping yet.

### Two deviations from the §7 plan, both intentional

1. **Name, not email.** §7 said email + password; the ask was name + password,
   so the login identifier is a username. Adding email later is an additive
   migration.
2. **SQLite, not Postgres.** Postgres remains the target. `DATABASE_URL` is the
   only thing that changes — the models are already SQLAlchemy 2.0 async, so
   the swap is `postgresql+asyncpg://…` plus installing `asyncpg`. Kept SQLite
   so this runs with nothing else installed.

`create_all()` also stands in for Alembic while the schema is one table. **Put
Alembic in before the second table**, or the first real migration is a manual
mess.

### Files

```
backend/
  requirements.txt
  app/
    main.py                # app, lifespan, CORS, router mounting
    core/config.py         # pydantic-settings; the only reader of the environment
    core/db.py             # async engine, session factory, Base, create_all()
    core/security.py       # argon2 hashing, JWT session tokens
    models/user.py         # User
    schemas/auth.py        # SignupRequest, LoginRequest, UserOut
    api/auth.py            # the four routes + current_user dependency
frontend/
  lib/api.ts               # typed client, credentials: "include"
  components/AuthForm.tsx  # shared login/signup form
  app/page.tsx             # signed-in / signed-out home
  app/login/page.tsx
  app/signup/page.tsx
```

### Endpoints

| Route | Behaviour |
|---|---|
| `POST /api/auth/signup` | 201 + session cookie. 409 if the name is taken, 422 if it fails validation. |
| `POST /api/auth/login` | 200 + session cookie. 401 on bad credentials. |
| `POST /api/auth/logout` | 204, clears the cookie. |
| `GET /api/auth/me` | 200 with the current user, 401 when signed out. |

Rules: names are 3–32 chars matching `^[A-Za-z0-9._-]+$`, passwords at least 8.

### Decisions inside the auth code

**Names are stored lowercase.** Otherwise `Harish` and `harish` become two
accounts. Signup and login both normalize, so case never matters at the door.

**Wrong password and unknown user return the identical 401**, and login verifies
against a dummy hash when no user matches so the two paths take about the same
time. Without that, response latency tells an attacker which names exist.

**The 409 comes from the unique constraint, not a pre-check.** Two concurrent
signups can both pass a "does this name exist" query; only the database can
actually decide.

**`needs_rehash` is checked on every successful login**, so raising argon2's
cost parameters later upgrades existing passwords as people sign in.

**Sessions are a JWT in an httpOnly cookie** — `SameSite=Lax`, `Path=/`, 7-day
expiry, `Secure` off only because dev is HTTP. **Set `COOKIE_SECURE=true` and a
real `SECRET_KEY` anywhere else.** With `SECRET_KEY` unset the app generates one
per process and logs a warning, which means every restart signs everyone out.

**`cookie_secure` and `cors_origins` are the two settings that must change on
deploy.** CORS runs with `allow_credentials=True` against an explicit origin
list — a wildcard origin is invalid with credentials and the browser will
silently drop the cookie.

### Running it

Two terminals. Backend:

```bash
cd backend && .venv/bin/uvicorn app.main:app --reload --port 8000
```

Frontend:

```bash
cd frontend && npm run dev          # http://localhost:3000
```

Interactive API docs at `http://localhost:8000/docs`.

`localhost:3000` and `localhost:8000` are different *origins* (so CORS applies)
but the same *site* (ports don't affect SameSite), which is why a `Lax` cookie
works in dev. Behind one domain in production this gets simpler, not harder.

### Verified

Backend, via curl: signup 201; `/me` 200 with cookie; duplicate name 409;
wrong password 401; unknown user 401 (identical body); `HARISH` logs into the
`harish` account; password under 8 chars 422; name with a space 422; `/me`
without a cookie 401; logout 204; `/me` after logout 401. Cookie flags confirmed
`HttpOnly; Max-Age=604800; Path=/; SameSite=lax`.

Frontend, in Chrome: signup rejects a taken name with the server's message;
fresh signup redirects home and shows the session; reload keeps it; sign-out
clears it; login shows "Incorrect name or password" on a bad password and
`SPICE-ROUTE` signs into `spice-route`. `tsc --noEmit`, `eslint`, and
`next build` all clean; no console or hydration errors.

### Still to do, next release

One migration, `DROP COLUMN restaurants.self_delivery_fee_paise`. It cannot ship
with this release for the reason above — the running containers still read it —
and it must not be forgotten, because a stale money column is exactly the reader
trap the rename was meant to avoid. Nothing else is outstanding.

### Not built

Password reset, email, rate limiting on login, account deletion, roles,
`restaurant_id` scoping, CSRF tokens. **Rate limiting and CSRF should land
before this is exposed publicly** — a `Lax` cookie blocks cross-site form POSTs
but is not a substitute for CSRF tokens on a real deployment.

---

## 9. Configuration

Copy `.env.example` to `.env`. `.env` is gitignored and must never be committed.

| Variable | Purpose |
|---|---|
| `WHATSAPP_PHONE_NUMBER_ID` | From App Dashboard → WhatsApp → API Setup. The numeric ID, not the phone number. |
| `WHATSAPP_ACCESS_TOKEN` | Temporary token, **24-hour life**. Regenerate on the day you record. |
| `WHATSAPP_RECIPIENT` | Your number, international format, digits only, no `+`. Must be confirmed under "To". |
| `WHATSAPP_VERIFY_TOKEN` | You invent it. Must match Meta's webhook config exactly. Default `nokvo_dine_verify`. |
| `WHATSAPP_APP_SECRET` | Optional. Enables `X-Hub-Signature-256` verification. |
| `GRAPH_VERSION` | Match the version in API Setup's sample cURL. Currently `v23.0`. |
| `QWEN_API_KEY` | Optional. **Leave empty for recordings** — forces the deterministic path. |
| `QWEN_BASE_URL` | OpenAI-compatible endpoint. Default DashScope International. |
| `QWEN_MODEL_SMALL` / `QWEN_MODEL_MEDIUM` | `qwen-flash` / `qwen-plus`. Tiered routing: classification on small, conversation on medium. |
| `DRY_RUN` | `1` prints agent replies without sending them. |
| `PORT` | Webhook server port. Default `8080`. |

---

## 10. Running it

**Offline rehearsal — no credentials, no network:**

```bash
python3 verify_whatsapp.py # end-to-end check of the real webhook path
python3 simulate.py -i     # interactive
```

Use this to test every change. It costs nothing and doesn't burn a 24-hour token.

**Live:**

```bash
./start.sh                 # loads .env, runs webhook.py on :8080
ngrok http 8080            # second terminal
```

Then in App Dashboard → WhatsApp → Configuration → Edit: set the callback URL to
`https://<ngrok-url>/webhook` and the verify token to your
`WHATSAPP_VERIFY_TOKEN`, save, then **Manage → tick `messages`**. That last
click is separate from saving the URL and is the most common reason nothing
inbound ever arrives.

**⚠️ Shared tunnel.** The reserved ngrok domain
`chaps-robotics-census.ngrok-free.dev` is **shared with NOKVO One's Plivo
webhooks and the Meta Ads OAuth callback**. Pointing it at this demo takes those
services offline. Use an ephemeral ngrok URL unless you specifically need the
reserved domain.

`RUNBOOK.md` has the full screencast script and the failure-mode table
(`131030` = recipient not confirmed, `131047` = outside the 24-hour window, etc.).

---

## 11. Blockers on the App Review submission

Outstanding on app `1380264684311808`:

- [ ] **Privacy policy URL — currently null, this blocks submission**
- [ ] App icon (1024×1024)
- [ ] Verified contact email
- [ ] Category changed from `ALL`
- [ ] Data deletion URL
- [ ] Data Use Checkup completed

The privacy-policy and data-deletion URLs need somewhere to live. The console
build ([§7](#7-first-build-restaurant-console)) doesn't produce them on its own,
so these two static pages should be shipped alongside P1 rather than waiting —
the null privacy policy URL blocks the submission outright.

---

## 12. Open decisions

Resolved on 2026-08-17 and moved to [§7](#7-first-build-restaurant-console):
first frontend surface, persistence, multi-tenancy model, console auth.

Still open:

- **Version control.** This is not a git repo. It should be, **before** the
  FastAPI work starts, so the working App Review build stays recoverable.
- **Whether the app deploys to Azure too, or only the database lives there.**
  Postgres and Key Vault are live ([§14](#14-azure)); Container Apps for the API
  and hosting for the Next.js frontend are not provisioned.
- **Menu source of truth during P0.** `menu.json` seeds Postgres, but whether it
  stays as a fixture for `simulate.py` or is retired entirely isn't decided.
- **Where the central discovery bot lives.** The product is a discovery bot
  *plus* per-restaurant agents. Only the per-restaurant half is designed.
- **When cross-restaurant taste sharing is switched on.** Built and tested
  ([§26](#26-cross-restaurant-taste-knowledge-graph-2026-08-18)), gated behind
  `taste_graph_enabled=False`. Blocked on the privacy policy describing
  preference sharing between businesses, which the pending App Review points at.
- **Whether backend secrets live in `backend/.env`.** They currently exist only
  in the running process's environment; two of them are not in Key Vault, so a
  restart is harder than it should be. **This got worse on 2026-08-21**:
  [§36](#36-gupshup-as-an-interim-bsp-behind-a-provider-seam-2026-08-21) adds
  five more, and `whatsapp-credentials-key` in particular is one whose loss
  makes every stored provider token unreadable. It belongs in Key Vault before
  a real restaurant connects.

Resolved on 2026-08-21 and moved to
[§36](#36-gupshup-as-an-interim-bsp-behind-a-provider-seam-2026-08-21): **how
restaurants reach WhatsApp before App Review clears** (a BSP, behind a seam),
and **how a tenant moves off it afterwards** (a per-tenant column and a
refusing preflight, not a flag day).

---

## 13. Decision log

| Date | Decision |
|---|---|
| 2026-08-16 | Split the Meta apps so ads work can't threaten the WhatsApp integration. |
| 2026-08-16 | Dropped `catalog_management` from App Review — no catalog code, unsatisfiable screencast. |
| 2026-08-16 | Demo agent built stdlib-only so nothing can fail to install mid-recording. |
| 2026-08-16 | Money as integer paise; model never touches pricing. |
| 2026-08-17 | **FastAPI adopted as the project's main backend framework.** |
| 2026-08-17 | **Next.js 15 + AI SDK v5 + Tailwind + shadcn/ui adopted as the frontend**, for generative UI with a Python backend. |
| 2026-08-17 | FastAPI service to be built alongside `webhook.py`, cut over only after App Review approval. |
| 2026-08-17 | **First frontend surface: the restaurant/merchant console.** Its generative UI is a merchant copilot that proposes structure for deterministic code to commit. |
| 2026-08-17 | Persistence: Postgres 16 + SQLAlchemy 2.0 async + Alembic. Money as `BigInteger` paise. |
| 2026-08-17 | Multi-tenancy: single DB, shared schema, row-level `restaurant_id` scoping. Tenant resolves from `phone_number_id` inbound. |
| 2026-08-17 | Console auth: email + password (argon2, httpOnly cookie JWT). Not Facebook Login — avoids adding a permission to a pending review. |
| 2026-08-17 | Noted that Embedded Signup is gated on the pending `whatsapp_business_management` approval; unblocked work sequenced first. |
| 2026-08-17 | Auth built: name + password, not email — following the ask over the §7 plan. Email is an additive migration later. |
| 2026-08-17 | Auth ships on SQLite, not Postgres, to keep it runnable with nothing installed. Models are already async SQLAlchemy, so it's a `DATABASE_URL` change. |
| 2026-08-17 | `create_all()` stands in for Alembic while the schema is one table. Alembic must land before the second table. |
| 2026-08-17 | Frontend scaffolded on **Next.js 16.3.1 / React 19 / Tailwind 4** — newer than the §3 note, which said 15. The AI SDK plan is unaffected. |
| 2026-08-17 | **Hosting: Azure.** Resolves the open hosting question. |
| 2026-08-17 | Dine gets its **own resource group**, never `rg-nokvo-prod` — that group runs another product in production. Same reasoning as the Meta app split. |
| 2026-08-17 | Test tier first: Postgres Flexible B1ms + Key Vault only. Registry, Container Apps, and frontend hosting deferred to the deploy phase. |
| 2026-08-18 | **Cross-restaurant taste graph is a deliberate exception to row-level tenancy.** Only derived attributes cross; provenance is stored for consent and erasure but never readable. |
| 2026-08-18 | Two-tier consent: within-restaurant learning needs none, crossing is opt-in after a first completed order. Declining is remembered so it is never re-asked. |
| 2026-08-18 | Taste graph lives in **Postgres + pgvector**, not a graph database. Two-hop traversal, small volumes, one transaction. Stable string node keys keep the exit cheap. |
| 2026-08-18 | `preference_signals` is an **append-only log**, not a queue — edges hold a collapsed sum, and a sum cannot be un-summed. A table rather than a second Event Hub, to avoid surgery on the live ordering relay. |
| 2026-08-18 | Allergens may only **suppress** candidates, never support a claim. Model-inferred allergens are refused outright. |
| 2026-08-18 | Similar-diner recommendation deferred with a measurable trigger, not an indefinite "later" — CF must beat the content-based recommender on held-out orders before a graph engine is worth it. |
| 2026-08-18 | Order lifecycle gains `preparing` and `out_for_delivery`. Forward skips allowed, backwards forbidden; `_ALLOWED` derived from `LIFECYCLE` so it cannot drift. |
| 2026-08-18 | **Two distinct cancellation rights**: the system permits `new`+`preparing` (a restaurant may cancel what it cannot cook), a diner only `new`. |
| 2026-08-18 | Console status changes route through `OrderService.set_status()`. Assigning `order.status` directly skipped every transition check and emitted no event at all. |
| 2026-08-18 | The composer answers questions; it never paraphrases a decision. Gated on `outcome.message is None`. |
| 2026-08-19 | **`order_modification` refuses at every status** — cancel-and-replace destroys a real order first, and a diner who goes quiet mid-flow ends up with neither. |
| 2026-08-19 | Reconcile **Rule E**: `order_modification` → cart update when the dish is in the cart and a quantity is stated. Cart membership is the whole discriminator. |
| 2026-08-19 | Secrets live in gitignored `backend/.env`, **every value single-quoted** — unquoted values are truncated at the first `;` when sourced. |
| 2026-08-19 | **Admission control at placement**: closed, paused, at capacity, or a dish sold out since it entered the cart. Every refusal is a specific sentence relayed to the diner. |
| 2026-08-19 | Structured `opens_at`/`closes_at`/`timezone` alongside the human-readable `hours`. NULL means always open, so no existing restaurant changed behaviour. |
| 2026-08-19 | **Auto-cancel on SLA breach**, chosen over escalation. Fenced by four guards: `new` only, per-restaurant timeout, a mandatory prior warning, and an advisory lock. |
| 2026-08-19 | Orders stuck in `preparing` are flagged and **never** auto-anything — the kitchen has committed to real food. |
| 2026-08-19 | **Notifications are driven from Postgres, not Kafka.** A customer-facing message must not stop flowing because a broker is unreachable. |
| 2026-08-19 | The 24h WhatsApp window is read from `processed_messages.received_at`, which already existed. Outside it, notifications are `skipped_window` and never attempted. |
| 2026-08-19 | `cancelled_by` and `cancellation_reason` recorded; a restaurant rejecting must pick a reason (422 without one), and the reason reaches the diner. |
| 2026-08-21 | **Gupshup adopted as an interim BSP**, so restaurants can take real orders while Meta App Review is still PENDING. Built as a seam to be crossed, not an integration to be ripped out. |
| 2026-08-21 | **Embedded Signup over OBO.** The restaurant's own Meta portfolio owns the WABA; Gupshup is only a connected solution partner. Leaving is then a solution-partner change, not a phone-number migration. |
| 2026-08-21 | **Restaurants bring their own number**, and NOKVO's wallet pays Gupshup for everyone. The number never belonged to NOKVO, so nothing about it has to be unwound on exit. |
| 2026-08-21 | **`whatsapp_accounts.provider` is a per-tenant column, not a setting.** This is what makes the cutover restaurant-by-restaurant instead of a flag day. |
| 2026-08-21 | **No internal message format.** Gupshup's passthrough speaks Meta's payloads and its v3 callbacks deliver Meta's envelope, so the seam is a transport adapter and `payloads.py` is shared verbatim. |
| 2026-08-21 | **Two subscription columns**: `subscribed_at` (we called) and `subscription_verified_at` (we read it back and saw ourselves). Only the second may promote an account to `live` — §2's trap, generalised. |
| 2026-08-21 | **Onboarding is polled, not evented** — Gupshup documents no completion webhook, so `OnboardingReconciler` is the only path to `live`. |
| 2026-08-21 | Provider tokens are **Fernet-encrypted at rest** with rotation support; an unset key REFUSES rather than degrading to plaintext. |
| 2026-08-21 | **`app/messaging/whatsapp.py` deleted.** `MetaChannel` is `WhatsAppSender` widened and per-tenant; two WhatsApp senders is the duplication the seam exists to prevent. |
| 2026-08-21 | Migration **dry-runs by default and has no force flag**; `preflight` reports every blocker at once. `meta_tech_provider_ready` is hand-set because §2 records `devtools_app_review` as unreliable. |
| 2026-08-21 | **The menu ships as a Meta catalog**, supplementing the interactive list rather than replacing it — the list stays as the fallback when a catalog is unavailable. |
| 2026-08-21 | **A catalog `order` payload is never trusted for money.** Lines are re-priced from `menu_items`; the claimed price is logged when it differs, as the only measurement of catalog drift. |
| 2026-08-21 | A submitted catalog cart becomes a **CartService cart and is confirmed**, not an order — so admission control still runs and there is a turn in which to ask for spice. |
| 2026-08-21 | **`catalog_products` records what we believe is in the catalog**, because deletes are impossible without it: a removed menu row leaves nothing that knows a product was pushed. |
| 2026-08-21 | **Dishes without a photo are excluded, not placeholdered**, and the console names them on `/menu` where the photo is uploaded. |
| 2026-08-21 | Gupshup catalog management left as a **refusing stub** pending Phase 0 — the Partner Solution permissions granted do not mention catalogs. |
| 2026-08-21 | **The menu is the only source of truth for the catalog — permanently.** No catalog editor will be built; sync is one-way, and products the menu does not account for are deleted on reconcile however they got there. |
| 2026-08-27 | **Facebook Login added to console sign-in**, reversing the 2026-08-17 decision above. That entry's reason — "avoids adding a permission to a pending review" — does not apply: `public_profile` is granted to every app by default, so this needs no App Review and does not touch the pending `whatsapp_business_management` submission. |
| 2026-08-27 | **The same Meta app as Embedded Signup**, and no new setting. Meta user ids are app-scoped, so a second app would give one person two identities and two console accounts. |
| 2026-08-27 | **An account is matched on the Facebook id and nothing else** — never a matching name, and no email is requested so there can never be a second key to match on. A name collision renames the new account; it never merges two. |
| 2026-08-27 | **Facebook never grants a role or a restaurant.** A first sign-in creates an `owner` with `restaurant_id = NULL`, exactly what `signup()` creates. Otherwise Meta's account recovery would be NOKVO's staff-access recovery. |
| 2026-08-27 | **`users.password_hash` is nullable**, not a placeholder hash — and `verify_password` was fixed in the same commit to refuse a null rather than fall through to its timing dummy, whose plaintext is in this repository. |
| 2026-08-27 | **Unlinking the last way into an account is refused**, and `PUT /api/auth/password` exists so that refusal is an instruction rather than a dead end. |
| 2026-08-27 | **Restaurant owners sign in with Facebook only.** `login` refuses a non-staff account even when the password is correct — checked AFTER verification, so the form cannot be used to enumerate which accounts are NOKVO staff. |
| 2026-08-27 | **NOKVO staff keep passwords**, deliberately. They are who fixes a broken deployment, and a wrong `WHATSAPP_APP_SECRET` that locks every human out — including whoever would repair it — is not worth one login method. |
| 2026-08-27 | **The owner's console account is created by Embedded Signup**, from the `user_id` already in the `debug_token` reply the WABA is read from. It is the only moment NOKVO holds proof of who the owner is. |
| 2026-08-27 | **`provision_owner` reports, never raises.** A restaurant whose owner account could not be made still takes orders; failing the onboarding would discard a live WABA and a spent single-use code. |
| 2026-08-27 | **It never touches a staff account and never moves an owner between restaurants** — the two ways a completed popup could change somebody else's access. |
| 2026-08-27 | **Facebook sign-in finds accounts and never creates one**, reversing §39. Its premise was that signup was open anyway; signup was then deleted, so creating here would reinstate the open endpoint through another door. |
| 2026-08-27 | **`POST /api/auth/signup` deleted**, replaced by `python -m app.promote --create` for staff. It was the surface the 2026-08-23 vulnerability needed. |
| 2026-08-27 | **Account self-service is staff-only** — password, link and unlink all 403 for owners. Otherwise an owner could set a password `login` refuses, then unlink Facebook, and hold two proofs and no way in. |
| 2026-08-27 | **`restaurants.whatsapp_phone` is mirrored from the connected WABA**, in `OnboardingService._commit` — the one seam every promotion path goes through. Onboarding wrote the number only to `whatsapp_accounts.display_phone_number`, which nothing reads; discovery builds the diner handoff from the restaurant column, so every Embedded Signup restaurant went live with no way to hand a diner off. Found on the first real onboarding, not by a test. |
| 2026-08-27 | **The provider's number wins over one a human typed**, and the overwrite is logged. A staff-entered number that disagrees with the WABA is a `wa.me` link to a phone the bot never receives on. |
| 2026-08-27 | **An unparseable number is stored as NULL, never as a guess** — discovery falls back cleanly on null and cannot fall back from a number that simply does not answer. |
| 2026-08-27 | **The Embedded Signup config id is not interchangeable between two identical-looking configs.** Of two configs with the same name, variation, token type and permissions, `1892100831768379` returned Meta's generic error and `2579006432543145` worked. Deleted the broken one; nothing in the code could have distinguished them. |
| 2026-08-27 | **Testing Embedded Signup locally needs `allowedDevOrigins`.** Next 16 blocks cross-origin `/_next/*` by default, so a tunnelled console loses chunks, never hydrates, and runs no effects — with nothing in the browser console. Only the dev server logs the refusal. |
| 2026-08-27 | **`restaurants.tags` — what a kitchen calls itself, in its own words.** `cuisine` is one string and a restaurant is rarely one thing; a place doing Hyderabadi biryani, morning tiffin and late hours has three facts and one column, so two go unsaid and a diner searching for either never finds it. |
| 2026-08-27 | **The column ships with its consumer**, not ahead of it. `app/api/discovery.py` reads tags in all three matching paths — substring, fuzzy fallback and the craving search — so it is a search surface from the first commit rather than a text field waiting for a use. |
| 2026-08-27 | **A tag match is attributed to `cuisine`, not a fourth `matched_on` value.** A tag is the kitchen describing what it cooks, which is the claim `cuisine` makes; widening the union would mean teaching every consumer a distinction the diner cannot see. A real `cuisine` still wins when both hit. |
| 2026-08-27 | **Tags are bounded in the schema (12 × 24 chars), not at the column** — every tag becomes another `ilike` term on the path a diner waits on, so an unbounded array is a performance problem wearing a product's clothes. Lowercased and de-duplicated rather than refused; insertion order kept, because the first tag is the one a kitchen leads with. |
| 2026-08-27 | **A restaurant's menu is imported from its own PDF.** An Embedded Signup restaurant arrives connected and with an empty menu, and cannot take an order until every dish is typed in. `app/menu/` reads the PDF, proposes dishes, and a human accepts them. |
| 2026-08-27 | **Extraction proposes; it never writes a menu row.** `menu_imports` and `menu_import_items` are invisible to diners, discovery, the catalog and orders. `MenuImporter.publish()` is the only writer of a `MenuItem`, and it is README §5's pricing rule expressed as code rather than described. |
| 2026-08-27 | **An unreadable price is stored NULL, never guessed**, and publishing refuses an accepted dish that still has one — by name. A null forces the reviewer to look; a plausible wrong number does not, and that number would reach a diner as a real order at a real price. |
| 2026-08-27 | **`pypdf`, not PyMuPDF.** PyMuPDF is the obvious pick and is AGPL — a licensing problem for a commercial product, far cheaper to avoid than to unpick. `pypdfium2` is the permissive renderer if scanned menus are ever added. |
| 2026-08-27 | **The PDF is never stored.** The blob container is public-blob-read by design (§14) because WhatsApp fetches media by URL, and a menu PDF routinely carries the owner's phone number and address. What survives is `source_text` — the line each dish was read from, which is what a reviewer needs. The cost is honest: an interrupted extraction is re-uploaded, not resumed. |
| 2026-08-27 | **One service, two routers.** `app/menu/routes.py` holds the handlers; the merchant router binds the tenant from the session and the staff router takes it from the path. Copying the bodies would be twelve handlers drifting apart in *authorisation* code. |
| 2026-08-27 | **Text-layer menus only, for now.** The configured deployments are all text models, so a scanned or flattened menu fails with "it looks like a scan" rather than succeeding emptily. Vision is gated on a vision deployment existing. |
| 2026-08-27 | **There is no identity-only Facebook login on this app, and there cannot be.** Its Facebook Login for Business configurations may only request business permissions — `public_profile` is not selectable in the wizard, confirmed against the App Dashboard. `FB.login` with `scope` returns "this app needs at least one supported permission". |
| 2026-08-27 | **Restaurant owners sign in with a code sent to their WhatsApp**, replacing the Facebook sign-in built earlier the same day. `restaurants.owner_phone` was captured for exactly this — its own model comment says so — and it needs no Facebook account, no popup and no business permission. |
| 2026-08-27 | **Requesting a code says nothing about whether the number is known.** Same 202, same body, for a known number, an unknown one and a delivery failure — otherwise the endpoint is an oracle for which phone numbers run restaurants on NOKVO. Verification refuses with one sentence for the same reason. |
| 2026-08-27 | **Expiry and an attempt limit are what make six digits safe**, not the hash. `code_hash` is an HMAC so a leaked backup is not a leaked login; the attempt is spent BEFORE the comparison and committed, so hanging up mid-request still costs one. |
| 2026-08-27 | **The code is sent as an approved authentication template, never as text.** Free-form messages are confined to the 24-hour window and somebody signing in has by definition not just messaged us. An unset template REFUSES to send rather than falling back to text that works only for owners who happened to chat recently. |
| 2026-08-27 | **Every sign-in code is sent from NOKVO's own WhatsApp number**, not the restaurant's. Sending from the restaurant's WABA is circular on the day it matters — an owner whose WhatsApp has broken cannot receive the code that would let them sign in and see it. |
| 2026-08-27 | **A template is a WABA-scoped asset and cannot be shared** (Meta's own words), so per-restaurant sending would mean the same authentication template created and maintained on every WABA NOKVO onboards. One sender, one template. Meta's Template Library carries pre-categorised authentication templates; a hand-written one takes up to 24h of review per WABA. |
| 2026-08-27 | **`accepted` and `delivered` are different claims, and `login_codes` now records both.** A WABA with no currency configured accepted every login code with an HTTP 200 and delivered none; `delivered_at` was set from that 200, so the database showed a green tick for codes nobody received. README §2's lesson again: an acknowledgement is not evidence. |
| 2026-08-27 | **`routing.iter_statuses` had no caller.** It was written with the other envelope walkers and never wired up, so Meta reported `failed` with the exact reason on every dropped message and nothing read it — the truth existed only in ngrok's request inspector. Now handled in `webhooks.handle_statuses`. |
| 2026-08-27 | **Meta's failure text is stored verbatim.** "your WhatsApp Business account currency is not configured" is an instruction addressed to whoever must fix it; a paraphrase loses the specificity and the link. |
| 2026-08-27 | **A failed delivery does not burn the code.** The owner may have received it another way, and invalidating a valid code on our own delivery telemetry would be a second failure on top of the first. |
| 2026-08-27 | **Coexistence enabled: a restaurant keeps the WhatsApp it already runs on.** A number belongs to one WhatsApp account at a time, so the plain Cloud API flow asks an owner to DELETE the account their kitchen runs on — a conversation no rep wins. `featureType: whatsapp_business_app_onboarding` adds a first screen offering "connect the account you already have". |
| 2026-08-27 | **`featureType: ""` was not a placeholder, it was the setting that shut out every already-on-WhatsApp restaurant** — which is nearly all of them. Found only because the same wall was hit personally. |
| 2026-08-27 | **Which path was taken is derived from Meta's `platform_type`, never from the popup.** The browser is told, and the browser is not evidence — the same rule as `waba_id`. A request claiming coexistence while Meta reports Cloud API is still registered. |
| 2026-08-27 | **A coexistence number is never registered.** It is already registered to the handset; `register` would fail, and succeeding would be worse — it would take the number away from the person running their business on it. |
| 2026-08-27 | **A null `platform_type` reads as Cloud API, not as coexistence.** Every account onboarded before the field existed has one, and defaulting them the other way would silently stop registering new numbers. |
| 2026-08-28 | **`ACCOUNT_OFFBOARDED` / `ACCOUNT_RECONNECTED` are handled.** A coexistence restaurant that changes phone or reinstalls the app is detached from Cloud API by Meta and reattached minutes later. Sends fail throughout, so without this the window is a burst of errors with no state explaining them — for an owner who did nothing wrong. |
| 2026-08-28 | **`reconnecting` is its own status, not `suspended`.** They need opposite responses: `suspended` means Meta stopped the account and a human must look; this means wait. Collapsing them would queue a restaurant whose owner merely bought a new phone for manual review. |
| 2026-08-28 | **Pausing sends needed no new check.** `reconnecting` is simply absent from `ACTIVE`, so `can_send` is False and `registry.build_channel` returns a `NullChannel`. The status vocabulary was already the right mechanism. |
| 2026-08-28 | **`RECONNECTED` only promotes an account we ourselves paused.** Restoring a suspended or retired account on the strength of one webhook would be inventing a recovery. |
| 2026-09-08 | **A message's billing category comes from Meta's status webhook, never from the send path.** The category that gets billed turns on the category a template was APPROVED under, whether the 24-hour window was open on arrival, and whether a free entry point applied — none of which the sender holds. A locally-derived tally agrees with the invoice until the month it does not, and disagrees silently. See [§94](#94-the-message-type-tracker-and-the-webhook-nobody-was-listening-to-2026-09-08). |
| 2026-09-08 | **`POST /gupshup/{token}` was never running `handle_statuses`.** Only the Meta route added the task, and `ChannelProvider` defaults to `gupshup` — so on the provider every real restaurant is on, no delivery status was read at all. The 2026-08-27 currency incident's exact failure mode, still live on the other path. |
| 2026-09-08 | **Sent and billable are two columns, because they stopped agreeing.** Service conversations became free on 2025-11-01 and free entry points always were, so a count alone cannot be reconciled against a WhatsApp invoice — which is the only reason the tab exists. |
| 2026-09-08 | **A status with no `pricing` block is `unknown` and shown as "unclassified".** Dropping it under-reports invisibly; guessing is confidently wrong. A climbing unclassified count is how anyone notices a provider stopped passing pricing through. |
| 2026-09-08 | **One row per message, not per status.** `sent`, `delivered` and `read` all carry the same pricing block; `provider_message_id` is UNIQUE, so the failing insert IS the deduplication. Without it every number on the page is tripled. |
| 2026-09-08 | **A later status never overwrites a category already recorded.** Meta does not send `pricing` on every status, so counts would drain into `unknown` with nothing looking broken. The fill-in runs one way only. |
| 2026-09-08 | **The platform number's messages are kept with a null tenant, not dropped.** Sign-in codes are `authentication` — the priciest category — and NOKVO's own spend is the line nobody else watches. `whatsapp_message_usage` is therefore an ORPHAN table, not a cascade: a departing restaurant does not un-send what Meta already billed for. |
| 2026-09-08 | **The Search Console token is served from the page, not held as a secret.** Its whole job is to be public in the `<head>` where Google reads it; it grants no access and proves only domain ownership, so it sits beside `SITE_ORIGIN` in `lib/site.ts` rather than in Key Vault. Declared once at the ROOT layout and inherited — Next merges metadata down the segment chain, and neither public layout overrides `verification`. |
| 2026-09-09 | **Two Search Console verification methods are held at once**, an HTML file in `public/` and the meta tag, on different tokens. Losing verification stops reporting and re-verifying is a console round-trip, so the redundancy costs a 53-byte file. ⚠️ The browser's ` (1)` duplicate-download suffix is fatal and silent — Google fetches the exact filename — and `output: "standalone"` does not ship `public/`, so `frontend/Dockerfile`'s copy of it is load-bearing. |
| 2026-09-08 | **Either form Search Console hands out is accepted.** The same token is offered bare (for the meta tag) and prefixed `google-site-verification=` (for the DNS TXT record); the prefixed one pasted into a meta tag verifies nothing and fails silently, so the prefix is stripped in code rather than left as a trap. |
| 2026-09-14 | **Both provider defaults now say `meta_cloud`**, App Review having cleared on 2026-08-26. ⚠️ `settings.whatsapp_provider_default` is read by NOTHING — the value that decides a new connection is the `whatsapp_accounts.provider` column default, and there is no `server_default`, so neither moves a restaurant that is already connected. Flipped rather than deleted so nobody sets it believing it did something. See [§125](#125-voice-notes-and-the-bsp-that-is-no-longer-in-the-path-2026-09-14). |
| 2026-09-14 | **The Gupshup code stays, and blank `GUPSHUP_*` credentials are now the CORRECT production state.** The 2026-08-21 entry called it a seam to be crossed, not an integration to rip out; crossing it does not change that. The practical effect is that `voice.py`'s untested Gupshup media download is on a branch no tenant reaches. |
| 2026-09-14 | **Voice ordering is configured on, pilot-scoped.** ⚠️ `INBOUND_QUEUE_ENABLED` is an architecture switch, not a feature flag — it moves every inbound message onto `inbound_messages` — and voice without it RAISES at startup rather than dropping voice notes quietly. |
| 2026-09-14 | **`DEEPGRAM_LANGUAGE=multi`, which means no Telugu.** Nova-3's code-switching set is English/Spanish/French/German/Hindi/Russian/Portuguese/Japanese/Italian/Dutch; Telugu exists only as the monolingual `te`, which then drops English. A diner mixing English into Hindi is the ordinary case, so `multi` wins — and the setting is deployment-wide, not per restaurant. |
| 2026-09-14 | **A blank boolean in a tracked template is a BOOT FAILURE, not a safe default.** pydantic raises `bool_parsing` on the empty string, so the voice switches ship `false` filled in and are named on `CONFIG_NOT_CREDENTIAL`. `DEEPGRAM_API_KEY` is not on that list and stays blank — it is the credential. |
| 2026-09-14 | **`backend/.env` is stale and nothing reads it — `.env.dev` is the file `config.py` loads.** The old one still carries a full set of values and a header telling you to `source` it, so configuration written there is silently inert. It is where `whatsapp_credentials_key` was hiding, which is why four `tests/delivery/test_registry.py` tests had been failing locally. |
| 2026-09-14 | **A test fixture pins the branch it is the fixture for.** `tests/channels/test_webhooks.py` stubbed `handle_inbound` while reading `inbound_queue_enabled` from the ambient environment, so turning the queue on turned three transport-authentication tests red for a reason unrelated to authentication. |
| 2026-09-14 | **There was no opt-out in the production backend at all.** `NotificationStatus.skipped_opted_out` was declared and set nowhere, and `notifier.py` claimed STOP was handled by `agent.py` — the stdlib demo, not the live path. Marketing could not ship before it existed. See [§127](#127-marketing-phase-one-the-permission-before-the-product-2026-09-14). |
| 2026-09-14 | **Marketing consent is per-restaurant, so it is its own table and NOT a column on `diners`.** That table has no `restaurant_id` on purpose; agreeing to hear from one restaurant is not agreeing to hear from all of them. |
| 2026-09-14 | **A suppression record that can be deleted suppresses nothing**, so FORGET ME REVOKES marketing consent rather than deleting it — the single deliberate exception to §26's hard-delete rule. What survives is a phone id and a timestamp. |
| 2026-09-14 | **The STOP check is global, and it lives inside `grant`.** A diner who opted out then orders somewhere new has no row for that pair, so a per-row check would consent them — the suppression failing for exactly the restaurants that had not met them yet. |
| 2026-09-14 | **The promotions tick is the one box on the cart Flow that is never seeded**, because consent is an affirmative action each time rather than a setting inherited from March. An unticked box still marks `asked_at`, so nobody is nagged in chat afterwards. |
| 2026-09-14 | **The marketing templates are NOKVO's, and the owner fills a variable.** Meta reviews marketing templates by hand, so "the owner writes anything and we submit it" is a multi-day queue in front of a feature meant to be immediate. Three shapes, approved once per WABA at go-live. See [§128](#128-marketing-phase-two-three-shapes-and-one-where-clause-2026-09-14). |
| 2026-09-14 | **Every shape uses the same `{{1}}`/`{{2}}`/`{{3}}` layout**, because Meta matches parameters to placeholders BY POSITION and has no idea what they mean — a shape that reordered them would address diners by their restaurant's name, silently and only in production. |
| 2026-09-14 | **`marketing_templates` caches Meta's answer, it is not the answer.** Submission normally returns PENDING, and an APPROVED template can be PAUSED later without anyone telling us — so status is polled before a campaign is quoted, not written once and trusted. |
| 2026-09-14 | **One function produces recipients and the consent join is in its base query.** A second path that assembled diners and filtered them afterwards would work perfectly and be one refactor away from not working at all. The count and the list come from the same query, because one is the bill and the other is the send. |
| 2026-09-14 | **₹1.50 per message, and a quote below Meta's landed cost is REFUSED rather than discounted.** The rate moved ~10% once already; a constant would have kept selling at the old margin right through the next rise, and the first sign would be an invoice. See [§129](#129-marketing-phase-three-pay-for-it-then-send-it-2026-09-14). |
| 2026-09-14 | **The audience is frozen when payment starts — it is the bill and the send list at once.** But the freeze is a PRICE, not a permission: a diner who replies STOP after payment is still skipped, and the unspent amount becomes credit at the snapshotted price. |
| 2026-09-14 | **`payu.checkout_params` could not be reused: it registers a twelve-month mandate.** `oneoff_checkout_params` is the same chain minus `si_details` — and the five reserved udf slots still have to be there, which is the mistake that looks right and fails unexplained. |
| 2026-09-14 | **`nk` vs `mk` routes the shared PayU endpoint.** The subscription path registers the mandate, so telling the two apart by querying both tables and hoping would have left "a campaign payment registers a standing instruction" as a live failure mode. |
| 2026-09-14 | **`bot_enabled` PAUSES a campaign rather than skipping it.** The messages are paid for and nobody asked for a refund; an owner who took their WhatsApp back gets it back, and the campaign resumes when they return. |
| 2026-09-14 | **A per-diner weekly cap, because the WABA's quality rating is not one campaign's to spend.** Blocks downgrade the messaging tier, and that tier is shared with ordering, sign-in codes and order updates. |
| 2026-09-14 | **A compare-and-swap claim guards the send, not just the row lock.** `FOR UPDATE SKIP LOCKED` is a Postgres feature that SQLite omits silently — so the lock is absent from the entire test suite, and a concurrency test there proves nothing. `UPDATE … WHERE status='pending'` works on every dialect. See [§130](#130-ten-loopholes-in-a-suite-that-was-green-2026-09-14). |
| 2026-09-14 | **A payment that lands after a cancellation is credited, never swallowed.** `mark_paid` refusing a non-payable campaign is right for idempotency and silently kept a real payment for a campaign the owner had cancelled. |
| 2026-09-14 | **The marketing plan gate reads `Plan.marketing`, never the `unlock` headline.** Deriving it from the string would have refused `visibility_9` and `growth_12` — both sell marketing, neither says the word — which is a worse bug than the ungated feature it replaced. |
| 2026-09-14 | **Copying a pattern's shape while dropping its guard happened twice in one feature** — the sender's missing lock, and a return-URL builder reimplemented without billing's two 503s. A pattern is not its syntax. |
| 2026-09-14 | **Cashfree replaces PayU outright — a clean cut, because PayU never took money.** A mandate cannot be moved between gateways, so live mandates would have meant a re-authorization campaign instead of a code change. `e41a7c9b8d35` made `gateway` a VALUE twelve days earlier for exactly this; this is the first withdrawal on it. See [§131](#131-payu-out-cashfree-in-2026-09-14). |
| 2026-09-14 | **⚠️ The webhook signature INVERTS the rule that stood here.** PayU hashed a named field subset; Cashfree signs `timestamp + the raw bytes`. Verifying a re-serialized payload passes every local test and rejects every live webhook, so the route reads `request.body()` first and `verify_webhook` takes `bytes` with no dict overload. |
| 2026-09-14 | **The pre-debit notice became Cashfree's, but only because of the flow we picked** — their merchant-controlled mode hands it back. The 25-hour gap is still ours to respect, so the three-day lead survived the call that enforced it. |
| 2026-09-14 | **NPCI's quiet windows moved into the scheduled INSTANT.** Under PayU we executed the debit and deferred our own call; Cashfree executes on a date we name, so handing over a bare date would have quietly stopped honouring a rule that was never PayU's. |
| 2026-09-14 | **`consent_form` now makes a network call, which is what this migration gives back.** PayU's signed form meant an outage delayed a payment; a Cashfree outage can fail the onboarding step. Reported as 503, and refused up front when credentials are unset. |
| 2026-09-14 | **A finished voice note left no evidence it had ever been one**, so the tracker needed three metadata columns before it could count anything. `_process` rewrites audio into text on transcription and `_finish` erases the payload — a refusal leaves `error`, a SUCCESS left nothing, and a page built on what existed would have counted failures only. See [§126](#126-the-voice-tracker-and-the-three-numbers-that-did-not-exist-2026-09-14). |
| 2026-09-14 | **`error` is why a row ENDED, not a log of its attempts.** A retryable failure that later succeeded kept its error, which nothing read — until a tracker would have read it as a refusal and counted a working voice note as a broken one. Cleared on the success path. |
| 2026-09-14 | **The queue panel is not windowed and not voice-only.** A row parked three weeks ago is still parked, and turning voice on is what put EVERY inbound message on that queue — so `needs_review` is the price of the feature and belongs on its tab. |
| 2026-09-14 | **`viz-fill-*` moved to `components/charts/Palette.tsx`.** Tailwind cannot generate an interpolated class name, so a `<style>` block inside `MessageTracker` was the only thing defining them — and any second chart using the palette would have rendered with no fill unless that tab happened to be open. |
| 2026-09-16 | **The checkout form quotes a saved address before its pay button names a total**, and pins the quote through to placement. `place` was the only place a delivery was ever priced, which was safe only while `checkout.review` stood between the form and the money — and diner payments removed it. See [§133](#133-the-pay-button-named-a-price-nobody-had-asked-a-courier-about-2026-09-16). |
| 2026-09-16 | **A screen only names an amount it can be held to.** A typed address is not final until the candidate is picked on CONFIRM, so that path says "(estimated)" and "Place order" instead. Exactness there needs CONFIRM to stop being terminal — a new flow object and an irreversible publish — and is deferred as its own decision. |
| 2026-09-16 | **"Can a courier move this number" is `registry.couriers_for`, not the two restaurant flags.** No usable courier is the normal state here, and hedging on it would mark every exact bill an estimate until one is connected. |
| 2026-09-16 | **The diner can see a courier's rider.** Every tracking surface read `live_run`, which only ever answers for a restaurant's own rider, so an aggregator order showed none — under a button saying "Track your rider". See [§134](#134-the-rider-a-courier-sent-was-invisible-2026-09-16). |
| 2026-09-16 | **The courier's rider goes in the `status` string, not a new flow data key.** The tracker flow is published and Meta cannot update a published flow; a fifth key would cost a new flow object and every tenant repointed at it. |
| 2026-09-16 | **A courier gets no marker on our map, deliberately.** We store no coordinates for one — Uber sends a position we drop, Pidge's measured API has none — so the provider's own page is the live answer rather than a marker we would have to invent. |
| 2026-09-16 | **`courier_phone` stays in the console.** The self-delivery page publishes no rider's number either, and a courier's own tracking page carries a masked call button. |
| 2026-09-16 | **Pidge callbacks are read instead of silently dropped.** `_read` returned `None, None, None` for every provider but two, with no log line, so a Pidge push looked identical to no push at all. See [§135](#135-pidges-callbacks-were-being-thrown-away-without-a-word-2026-09-16). |
| 2026-09-16 | **An unmeasured contract is instrumented, not guessed.** The parser assumes only Pidge's measured order object, and logs the SHAPE — keys and types, never values — of anything it cannot read, so the first live callback measures the contract for us. |
| 2026-09-16 | **A push status is mapped explicitly, never through `_booking`'s `booked` default.** That default is right for a poll asking about a known order and wrong for an event we do not recognise. |
| 2026-09-16 | **Registering the callback URL is a Pidge-side step and cannot be automated** — their measured API has no webhook endpoint. The token is platform-wide, so it must never appear in the merchant console. |
| 2026-09-16 | **A courier callback URL is per restaurant, not per platform.** Each restaurant holds its own Pidge account, so the URL goes in their dashboard — and the platform token in a tenant's hands is a key to every other tenant's deliveries. See [§136](#136-one-callback-url-per-restaurant-and-the-lookup-that-could-have-crossed-tenants-2026-09-16). |
| 2026-09-16 | **An ambiguous callback is refused, never resolved by taking the first row.** Resolving by the provider's id alone is sound only while those ids are globally unique, which stops being true the moment each restaurant has its own account. |
| 2026-09-16 | **The callback token is minted once and never rotated by a reconnect.** Re-entering a password must not silently break a URL already registered with the provider; replacing it is its own deliberate action. |
| 2026-09-16 | **Phase three of courier tracking is gated on one measurement, not on a design.** Whether Pidge's order response carries rider coordinates cannot be provoked from an empty request — it only appears on a live delivery — so the poll now reports it once per process instead of a parser being written from a guess. See [§137](#137-phase-three-is-blocked-on-a-fact-so-the-fact-is-now-measurable-2026-09-16). |
| 2026-09-16 | **"No coordinates" is a result, not a failure.** It closes the map question rather than leaving it pending, which is what stops it being re-proposed by somebody who assumes it was never tried. |
| 2026-09-16 | **Uber's dropped `courier_update` is not a shortcut to a courier map.** Uber is not in `delivery_providers_enabled`, so building against its feed would be a feature verified against a payload this deployment never receives. |
| 2026-09-16 | **The pickup push stays deleted.** It was removed when the tracker became a live flow, and [§134](#134-the-rider-a-courier-sent-was-invisible-2026-09-16) — which put the courier's rider on that tracker — made the case against it stronger, not weaker. Recorded so the dead `order_out_for_delivery` kind is not mistaken for an oversight. |
| 2026-09-16 | **A dispatch that gives up now tells the diner.** The order stays `preparing` by design, so the tracker says "being cooked now" indefinitely and the failure was visible only in the console. See [§138](#138-phase-four-was-already-decided-against-and-the-real-gap-was-next-door-2026-09-16). |
| 2026-09-16 | **That message names no money and announces no cancellation.** The order is paid for, and `_give_up` deliberately decides nothing — so the notice states what is true and promises a person. |
| 2026-09-16 | **A courier's webhook secret may arrive in a header, not only in the URL.** Pidge's dashboard has separate URL and Auth Token fields, so the clean URL an operator pastes 404'd against a route that demanded a token segment — silently, on their side and ours. See [§139](#139-pidges-form-has-two-fields-and-our-url-only-had-one-2026-09-16). |
| 2026-09-16 | **Every plausible header is read, because authentication is by value.** The token must equal one we minted, so widening where we look for it cannot admit anyone — it only decides whether a correctly configured provider is understood. The one that authenticates is logged by NAME. |
| 2026-09-16 | **Restaurants are paid by Cashfree Payouts, not Easy Split.** A loop computes batches; a person releases them. Fully automatic transfers were rejected: a bug in the share calculation would pay every restaurant the wrong amount before anybody saw a screen. See [§140](#140-paying-restaurants-cashfree-payouts-and-a-button-a-person-presses-2026-09-16). |
| 2026-09-16 | **`split_at` is stamped when a transfer SUCCEEDS, never when one is queued**, so a failed batch leaves its orders owed. `payout_items.live` is what stops those same orders being queued twice in the meantime. |
| 2026-09-16 | **An unreachable gateway leaves a batch queued, not failed.** No status means the call never landed and a transfer may be in flight; failing it would return the orders for a second batch to pay. |
| 2026-09-16 | **A refund on an already-settled order is absorbed by NOKVO and counted.** Uncapped by decision, so `refunded_after_payout()` puts it on the Settler tab rather than in a bank statement. |
| 2026-09-16 | **Postgres forbids a subquery in an index predicate**, so "one live batch per order" is enforced by a flag on the item row rather than by a partial index over `payouts.status`. |
| 2026-09-17 | **A restaurant may be onboarded onto a 7-day free trial, once ever.** It grants the 6-month plan's features and takes no mandate. See [§141](#141-seven-days-of-a-plan-paid-for-by-nobody-2026-09-17). |
| 2026-09-17 | **§124's "nothing trades before the money has moved once" is reversed for that week, in ONE place.** `golive.paid()` is untouched; `ready_to_open` asks `entitled()` = `paid() OR trialling()`. Widening `paid()` would make every "have they paid" question in the system answer yes for a restaurant that has paid nothing. |
| 2026-09-17 | **Trial expiry is the first thing in `app/billing/` that closes a kitchen**, which `golive.py` otherwise forbids to protect §71.6. The exception is a restaurant that never paid at the end of a known window — not a failed charge on a paying one — and must stay that narrow. |
| 2026-09-17 | **A trial grants marketing and never `priority`.** §64's fairness rules constrain paid placement, and a free trial buying promoted ranking would rank an unpaid restaurant above paying ones. |
| 2026-09-17 | **Once-only leaks through restaurant deletion, knowingly.** Closing it needs a key that outlives the restaurant; deferred until reps are known to hold delete rights. |
| 2026-09-17 | **The console nav shows only what the plan bought**, computed server-side and carried on `/api/auth/me`. The frontend's own `PLANS` copy cannot answer it — its `Plan` type has no `marketing` field — so entitlement is never derived in the browser. See [§142](#142-the-nav-shows-what-the-plan-bought-2026-09-17). |
| 2026-09-17 | **`/api/analytics` is gated for the first time.** It had no plan check at all while the sheet sold analytics from the 3-month plan upward; hiding the tab alone would have been theatre. ⚠️ This REMOVES access from `basic_1` restaurants that have it today. |
| 2026-09-17 | **`Plan.analytics` is its own flag, not a reading of `Plan.marketing`**, even though the two cover the same plans today — one flag meaning two things breaks the day a plan sells one without the other. |
| 2026-09-17 | **The checkout flow diners actually use never asked for taste or marketing consent.** v2/v3 shipped with only `terms` and `save` while the static flow has carried four opt-ins since §26, so `ConsentSource.checkout` named a source nothing could produce. Restored. See [§143](#143-the-flow-diners-actually-use-never-asked-for-consent-2026-09-17). |
| 2026-09-17 | **Marketing consent is NOT required to place an order, and will not be.** Consent conditioned on a service it is not needed for is not freely given under DPDP, a coerced opt-in is not an opt-in at Meta, and complaints land on the integration the product runs on. `terms` is required because it is the contract for the service itself. |
| 2026-09-17 | **One implementation of checkout consent, in `navigation.record_checkout_consent`.** Two copies is precisely how the second flow shipped without any. |
| 2026-09-17 | **v2 and v3 must be re-provisioned and republished** before the new ticks reach a diner — Meta cannot update a published flow. Until then the code is correct and the form on a phone is the old one, which consents to nothing. |
| 2026-09-17 | **A restaurant can declare its menu prices GST-inclusive.** The flag changes where the tax comes from — added on top, or extracted from the price — and NEVER whether there is any. See [§144](#144-menus-priced-with-the-gst-already-in-them-2026-09-17). |
| 2026-09-17 | **Setting `tax_paise` to zero for an inclusive menu would be a filing error**, not a simplification: the tax invoice is built from it, split CGST/SGST, and issued under the restaurant's own GSTIN. |
| 2026-09-17 | **`invoices.taxable_paise` is no longer always the subtotal**, and `orders.tax_included` is a snapshot — reading today's flag would restate documents already issued. |
| 2026-09-17 | **Third-party delivery is off completely (§145)** — `delivery_providers_enabled` is empty and every restaurant is on `self_delivery`. The config change alone would have stranded orders: a restaurant with couriers gone and the switch still false matches neither dispatch path, so its food is cooked with nobody assigned and no row written. Migration `c81f4a27e6d3` ships in the same deploy and refuses to run while any wallet holds money or any delivery is live. |

---

## 14. Azure

Hosting is Azure. Provisioning is scripted in `infra/provision-test.sh`.

### Live test tier — provisioned 2026-08-17

| | |
|---|---|
| Account | `Officialnokvo@nokvo.org` |
| Tenant | `Officialnokvonokvo.onmicrosoft.com` (`86810afb-294f-4d8a-bb9c-ad51b703caea`) |
| Subscription | `82cdccc8-4766-4436-8162-d67f956fbb25`, Pay-As-You-Go, no spending limit |
| Resource group | `rg-nokvo-dine-test` (`centralindia`) |
| Postgres | `nokvo-dine-pg-test.postgres.database.azure.com` — v16.14, `Standard_B1ms`, 32 GB, HA off, 7-day backups |
| Database | `nokvodine`, admin `nokvoadmin` |
| Storage | `nokvodine82cdcc`, Standard_LRS Hot — container `menu-images`, **public blob read** |
| Key Vault | `nokvo-dine-kv-82cdcc` — `database-url`, `session-secret-key`, `storage-connection-string` |

**The blob container is public-read on purpose.** WhatsApp's Cloud API fetches
media *by URL*; a SAS link would expire and silently break images in diner
conversations. It needs `--allow-blob-public-access true`, which Azure defaults
off. Anything written there is world-readable — only processed menu images go in.

**This is a different subscription from the one holding `rg-nokvo-prod`.** That
stack lives under `niharkumar1407@gmail.com` / tenant `Hydie` and is not
reachable from this login at all — better isolation than a separate resource
group would have given.

This subscription's own `NOKVO-prod` group holds only a Cognitive Services
account (`nokvoprod`) — unrelated, no collision.

**It bills while it exists.** B1ms Burstable runs ~$12–15/mo plus storage. Tear
it down when it isn't needed:

```bash
az group delete --name rg-nokvo-dine-test --yes --no-wait
```

### Verified on the real database

`asyncpg` installed and in `requirements.txt`. Backend booted against Azure
Postgres, `create_all()` built the `users` table, and the full auth suite
passed: signup 201, `/me` 200, duplicate 409, wrong password 401, `AZURETEST`
case-folding into `azuretest`, logout 204, `/me` 401 after. The row is really
in Postgres with an `$argon2id$v=19$m=65536` hash. No server errors.

One behavioural difference from SQLite: `created_at` now returns **timezone-aware**
(`…Z`), because `DateTime(timezone=True)` is honoured for real. Anything that
compares timestamps to a naive `datetime.now()` will break — use
`datetime.now(UTC)`.

A test user `azuretest` is left in the database. Harmless; delete it whenever.

### ⚠️ `rg-nokvo-prod` is another product's production — stay out

The subscription surveyed on 2026-08-17
(`fb5a7fe2-3cf7-4305-ab3a-0badf4491c0c`, tenant `Hydie`, signed in as
`niharkumar1407@gmail.com`) already holds a **live stack that is not NOKVO
Dine**:

| Resource | Type | Note |
|---|---|---|
| `nokvo-api` | Container App | running, `minReplicas: 1` |
| `nokvo-pg-7x5lva` | Postgres Flexible | v16, `Standard_B2s` Burstable, 32 GB |
| `nokvo-redis-7x5lva` | Redis Enterprise | the expensive line item |
| `nokvo-cae` | Container Apps env | `bluemushroom-f459ba21.centralindia.azurecontainerapps.io` |
| `nokvoacr7x5lvalgoibuo` | Container Registry | |
| `nokvo-kv-7x5lva` | Key Vault | |
| `nokvo-portal` | Static Web App | eastasia |
| `nokvo-law-7x5lva`, `nokvo-ai-7x5lva`, `nokvost7x5lva`, `nokvo-id` | Log Analytics, App Insights, Storage, Managed Identity | |
| 5 metric alerts + 1 action group | Monitor | pg-cpu-high, pg-memory-high, pg-credits-low, redis-memory-high, app-replicas-near-max |

Other groups: `NiharPOC` (Cognitive Services experiments, plus a stray
`nokvo-secrets-4305` Key Vault), `NOKVO-test`, and four empty groups (`POC`,
`POC2`, `rg-nokvo-needles-production`,
`rg-nokvo1-nihar-neelala-049a7b-staging`).

**Dine never shares a resource group with that stack.** `provision-test.sh`
hard-refuses `rg-nokvo-prod` as a target. The Meta apps were split so an
ads-side problem couldn't threaten the WhatsApp integration; the same reasoning
applies to infrastructure.

### `rg-nokvo-prod` was STOPPED on 2026-08-17

On request, the stack was paused to stop it billing. **Nothing was deleted.**
`infra/stop-nokvo-prod.sh --restore` reverses all of it.

| Resource | State now |
|---|---|
| `nokvo-pg-7x5lva` | **Stopped** |
| `nokvo-api` | ingress disabled, `minReplicas: 0`, revision `nokvo-api--0000098` deactivated, **0 replicas** |
| 5 metric alerts | **all disabled** |
| `nokvo-redis-7x5lva` | **still running — still billing** |
| `nokvoacr7x5lvalgoibuo` | **still running — still billing** (~$5/mo) |
| `nokvo-portal` | Free tier, $0 |

Three things that will bite whoever restores this:

**Scaling to zero did not stop it.** `--min-replicas 0` left a replica running
and rolled a *new* revision (`0000098`, not the `0000097` that had been serving).
The compute only stopped once that revision was explicitly deactivated. Check
`az containerapp replica list`, not `runningStatus` — the latter still reads
`Running` with zero replicas.

**Restore must reactivate the revision.** Every revision is now inactive.
Re-enabling ingress and replicas alone leaves nothing to serve. The script's
`--restore` path handles this; a manual restore easily won't.

**Postgres auto-restarts after 7 days.** Azure will bring `nokvo-pg-7x5lva` back
on its own around **2026-08-24** unless it is stopped again or deleted. This is
a pause, not an off switch.

**Redis Enterprise and ACR have no stop.** Deleting them is the only way to end
those meters, and deletion was deliberately not done — "stop for now" is not
"destroy". Redis Enterprise `Balanced_B0` is likely the largest remaining cost.

### What the script creates

Test tier — cheapest sensible SKUs, no HA, no private networking:

| Resource | Default name | Spec |
|---|---|---|
| Resource group | `rg-nokvo-dine-test` | `centralindia`, tagged `project=nokvo-dine env=test` |
| Postgres Flexible | `nokvo-dine-pg-test` | v16, `Standard_B1ms` Burstable, 32 GB, 7-day backups, HA off |
| Key Vault | `nokvo-dine-kv-<sub-prefix>` | RBAC auth, 7-day soft delete |

Secrets written: `database-url` (asyncpg, `ssl=require`) and
`session-secret-key`.

Every default is an environment variable override — `RG`, `LOCATION`,
`PG_SKU`, `KV_NAME`, and the rest.

### Running it

```bash
./infra/provision-test.sh            # dry run — prints the plan, creates nothing
./infra/provision-test.sh --apply    # creates, after an interactive y/N
```

It is re-runnable: each resource is checked for existence first. Teardown is
`az group delete --name rg-nokvo-dine-test --yes --no-wait`.

Then point the backend at it:

```bash
cd backend && .venv/bin/pip install asyncpg
export DATABASE_URL="$(az keyvault secret show --vault-name <kv> --name database-url --query value -o tsv)"
export SECRET_KEY="$(az keyvault secret show --vault-name <kv> --name session-secret-key --query value -o tsv)"
.venv/bin/uvicorn app.main:app --port 8000
```

That is the whole SQLite → Postgres switch, because the models are already
async SQLAlchemy. `asyncpg` is not in `requirements.txt` yet.

### Details that will bite otherwise

**The Postgres firewall opens to one IP** — whoever ran the script. Home IPs
rotate; when connections start timing out, that is why. Add an IP with
`az postgres flexible-server firewall-rule create`.

**The admin password is generated and written straight to Key Vault.** It is
never printed and never stored on disk — the dry run redacts it. It is still
passed as an argv to `az`, so it is briefly visible to `ps` locally. Rotate it
before anything real depends on it.

**An RBAC Key Vault denies its own subscription owner** until a role is
assigned, and that assignment takes ~30s to propagate. The script grants
itself Key Vault Secrets Officer and retries the first secret write six times.

**Provider registration bit us exactly as predicted.** The new subscription had
`Microsoft.DBforPostgreSQL`, `Microsoft.App`, `Microsoft.ContainerRegistry`, and
`Microsoft.OperationalInsights` all `NotRegistered`; only `Microsoft.KeyVault`
was ready. Postgres and Log Analytics are registered now (took ~60s). **The
remaining two still need `az provider register -n <name>` before the deploy
phase.** Unregistered providers fail in a way that reads like a permissions
error, so check first:

```bash
az provider show -n Microsoft.App --query registrationState -o tsv
```

### Why Container Apps, when the deploy phase arrives

The existing stack proves the pattern: a Container App gets a stable HTTPS FQDN
on `*.azurecontainerapps.io`. That is what
[§10](#10-running-it) needs — it retires the shared
`chaps-robotics-census.ngrok-free.dev` tunnel and gives Embedded Signup a
permanent callback URL. Scale-to-zero keeps an idle test service near free,
which the production app opposite it does not do (`minReplicas: 1`).
| 2026-08-17 | Azure test tier **provisioned** under `Officialnokvo@nokvo.org` / sub `82cdccc8…` — a different subscription entirely from `rg-nokvo-prod`, so isolation is total rather than group-level. |
| 2026-08-17 | Backend verified against Azure Postgres 16.14; `asyncpg` added. `created_at` is now tz-aware, unlike on SQLite. |
| 2026-08-17 | **Alembic replaces `create_all()`.** Schema is owned by migrations; the app no longer creates tables on boot. Old `users` table dropped for one clean initial revision. |
| 2026-08-17 | **Console built: Orders, Menu, Support, Analytics, Marketing** behind a nav bar. Orders/Menu/Analytics real; Support and Marketing are routed empty states naming their blockers. |
| 2026-08-17 | `order_items` is a snapshot with `ON DELETE SET NULL` — deleting a menu item must never delete order history. |
| 2026-08-17 | Cross-tenant fetches return 404, not 403, so a response can't confirm an id exists in another restaurant. |
| 2026-08-17 | Auth gate is client-side, not `proxy.ts` — a cookie-reading proxy fails open once the API moves to its own domain. |
| 2026-08-17 | **Menu items gained photo, macros, ingredients and tags.** Azure Blob storage account provisioned; container public-read because WhatsApp fetches media by URL and SAS links expire. |
| 2026-08-17 | Allergens offered and declined — recorded as a known food-safety gap, not an oversight. |
| 2026-08-17 | Macros nullable and `Numeric(5,1)`; seeded as null because inventing nutrition data for real dishes is misleading. |
| 2026-08-17 | Uploads re-encode to WebP to strip EXIF (phone photos carry kitchen GPS) and prove file type by decoding, never by `content-type`. |
| 2026-08-17 | **Intent router built** at `backend/app/router/` — fastpath → embedding kNN → phi-4-mini, routing to phi-4-mini / mistral-small / deepseek-flash. Config-driven via `routing.json`. |
| 2026-08-17 | Deployed `text-embedding-3-small` (120 units) for the semantic tier; embedding quota is 1000 units vs 20 for chat models. |
| 2026-08-17 | Router escalations do not stack, and multi-intent is scored rather than maxed, so breadth alone can't force the priciest model. |
| 2026-08-17 | Live eval took the router 72% → 94% by fixing `unknown`-overrides-real-answer, routing-vs-intent confidence, and thin Hindi/Telugu exemplars. |
| 2026-08-17 | **Router index moved to pgvector.** `exemplar_vectors` table + HNSW; kNN runs in Postgres via `<=>`. Ephemeral `.npz` cache deleted. |
| 2026-08-17 | `azure.extensions` is a *dynamic* parameter — enabling pgvector needed no restart and took no downtime, contrary to the plan's warning. |
| 2026-08-17 | **`POST /api/chat` built** in `app/chat/` — AI SDK stream protocol, 429 falls back one tier *up*. Router↛chat dependency asserted by test. |
| 2026-08-17 | **`language_capability` measured**: `phi-4-mini: ["te"]` only. mistral/te-en failure left unacted — n=1 contradicting an explicit spec example. |
| 2026-08-17 | **phi-4-mini scored 0/5 clean, failing on-topic in English** — a grounding/instruction problem, not language. Blocker on it serving simple intents. |
| 2026-08-17 | **`rg-nokvo-prod` stopped** (Postgres stopped, container app deactivated, alerts disabled). Nothing deleted; reversible via `infra/stop-nokvo-prod.sh --restore`. Redis Enterprise and ACR keep billing — no stop exists for either. |

---

## 15. The console (built 2026-08-17)

Five pages behind a persistent nav bar: **Orders, Menu, Customer Support,
Analytics, Marketing.**

Orders and Menu are real — Postgres tables, FastAPI endpoints, working UI.
Support and Marketing are routed and laid out with empty states that name what
they need, because neither has a data model yet and Marketing is blocked on App
Review. Analytics is real, computed from seeded orders.

### Alembic replaced `create_all()`

The debt from §8 came due. The schema is now Alembic's alone; the app never
creates tables on boot. Two revisions: the console schema, then unique
`(restaurant_id, slug)` constraints on the menu tables.

```bash
cd backend
export DATABASE_URL="$(az keyvault secret show --vault-name nokvo-dine-kv-82cdcc --name database-url --query value -o tsv)"
.venv/bin/alembic upgrade head
.venv/bin/python -m app.seed          # idempotent
```

`alembic/env.py` reads the URL from `app.core.config.settings`, not from
`alembic.ini`, so migrations and the app can never point at different databases.

**The old `users` table was dropped** to get one clean initial migration rather
than a fragmented history. It held two test accounts; the demo restaurant, menu,
and orders are all reseedable.

### Schema

`restaurants` → `menu_categories` → `menu_items`, and `orders` → `order_items`.
Money is `BigInteger` paise everywhere.

`order_items` is a **snapshot** — name, price, qty and spice copied at order
time. `menu_item_id` is nullable with `ON DELETE SET NULL`, so deleting a menu
item can never delete order history, and editing a price never rewrites an old
bill.

### Endpoints

```
GET    /api/menu                      categories with nested items
POST   /api/menu/items                create (slug generated, collisions suffixed)
PATCH  /api/menu/items/{id}           edit, incl. availability
DELETE /api/menu/items/{id}
GET    /api/orders?status=new|completed
PATCH  /api/orders/{id}               status transition
GET    /api/analytics/summary         counts, revenue, average, top 5 items
```

Aggregation runs in SQL, not in Python over a full table scan.

### Tenant scoping

`app/core/tenancy.py` resolves `restaurant_id` from the session and is the only
way routes get it. A missing link returns **409, not 404** — the account is
valid, it just isn't attached to a restaurant.

Fetching something that belongs to another tenant returns **404, not 403**: a
distinct 403 would confirm the id exists somewhere else.

Signup attaches new accounts to the sole restaurant while exactly one exists,
and to nothing once there are two — guessing between tenants is the one mistake
this must never make. Embedded Signup replaces that, and is blocked on §7's P2.

### Frontend

Route group `frontend/app/(console)/` — the parentheses keep it out of the URL,
so the routes are `/orders`, `/menu`, `/support`, `/analytics`, `/marketing`.
`/` is now a fork: signed in → `/orders`, otherwise → `/login`.

`components/AuthContext.tsx` calls `/api/auth/me` **once** and shares the user
by context, so five pages don't fire five identical requests.

**The gate is client-side, deliberately not `proxy.ts`.** Next 16 renamed
`middleware` → `proxy`, and it could read the session cookie today only because
`localhost:8000` and `localhost:3000` share a cookie host. Once the API has its
own domain that stops being true and the gate fails *open*. The client guard
works under any topology, and it is a rendering decision, never a security
boundary — FastAPI authorises every request regardless.

`lib/money.ts` mirrors `rupees()` in `agent.py`. Paise stay integers in state
and on the wire; the menu editor takes rupees and converts before sending.

### Two things that broke, and why

**`POST /api/menu/items` 500'd on a NOT NULL `slug`.** Seeded items take a slug
from `menu.json`; console-created ones had none. Fixed with a generated slug
plus a unique `(restaurant_id, slug)` constraint — which the seed already
depended on without it being enforced.

**ESLint rejected `void load()` inside `useEffect`.** Next 16 ships React
Compiler's `set-state-in-effect` rule, which can't see that the setState happens
after an `await`. Both data-loading pages use a promise chain instead. Also,
Next's generated `LayoutProps<T>` takes a single route, so the route-group
layout is typed plainly.

### Verified

`alembic upgrade head` clean; seed idempotent across two runs (13 items, no
duplicate orders); `tsc --noEmit`, `eslint`, `next build` all clean with all
five routes prerendered; every endpoint 401s without a cookie.

Driven in Chrome: signed in → `/orders`; marked an order complete and watched it
move New 3→2, Completed 5→6; toggled a menu item's availability and confirmed it
survived a full reload; Analytics reflected the completed order (75%); signed
out and a direct hit on `/analytics` redirected to `/login`. No console or
hydration errors, no server tracebacks.

`python3 simulate.py` still prints the ₹420 + ₹21 + ₹39 = ₹480 bill. The
stdlib App Review artefact is untouched.

### Known rough edge

On a freshly navigated `/login`, the **first** keystrokes can land before React
hydrates and are dropped — the fields stay empty and it looks broken. Retyping
works. Reproducible under automation; a human typing at normal speed will rarely
beat hydration, but it is real.

### Demo data

8 seeded orders, all `is_demo = true`. Remove with
`DELETE FROM orders WHERE is_demo;`. The menu and restaurant are **not** flagged
— that is the real menu.

---

## 16. Menu item detail (built 2026-08-17)

Each item now carries a **photo, description, macros, ingredients, price and
tags**. The Menu page is an image-forward card grid; editing moved into a modal,
because ten fields do not fit in a table row.

### Deliberate omission: allergens

Offered and declined. Ingredients are listed, but nothing machine-readable flags
nuts, dairy or gluten, so a diner filtering for allergies gets no help. Recorded
because it is a food-safety gap rather than an oversight — a `text[]` column and
a chip input would close it.

### Schema

`menu_items` gained `image_url`, `image_blob`, `calories`, `protein_g`,
`carbs_g`, `fat_g`, `ingredients`, `tags`.

Nutrition is **nullable throughout** — a `0` would read as "zero calories"
rather than "unknown" — and `Numeric(5,1)`, not float. Money stays integer
paise; this is a different quantity and doesn't bend that rule.

`image_blob` stores the object name separately from the URL so replace and
delete can remove the old blob. Parsing a name back out of a URL is fragile.

**`tags` is not `spice`.** `spice` stays an ordered level (`none|mild|medium|hot`)
that the WhatsApp agent drives its spice picker from. `tags` are free labels. An
item can be `spice: "hot"` and tagged `tangy`. Tags are lowercased and
de-duplicated on write, so `Spicy` and `spicy` can't both exist.

### Upload safety — `POST /api/menu/items/{id}/image`

This is the only endpoint that accepts arbitrary bytes, so `app/core/storage.py`:

- **Reads in 64 KB chunks against a 5 MB cap**, aborting mid-stream. `await
  file.read()` would pull the whole body into memory before any check could
  reject it.
- **Proves the file type by decoding it.** The client's `content-type` is never
  trusted — a JPEG header on a script is trivial to fake.
- **Caps `Image.MAX_IMAGE_PIXELS`** at 50M. A 2 KB file can decode to gigabytes.
- **Re-encodes to WebP rather than storing the original**, which strips EXIF.
  Phone photos routinely carry the kitchen's GPS coordinates.
- **Randomises the blob name.** A user-supplied filename is a path-traversal and
  overwrite vector.
- Flattens alpha onto white, or a transparent PNG becomes a black box on a card.

Upload happens *before* the DB commit: better to leak one blob than to point a
row at an image that was never stored. Replace and delete both remove the old
blob, and deleting an item takes its photo with it.

### Frontend

`components/MenuItemDialog.tsx` (all fields), `ImageUpload.tsx` (click or
drag-drop, preview, replace, remove), `ChipInput.tsx` (ingredients and tags,
Enter to commit, Backspace to pop).

Macros cross the wire as **strings**, not numbers: Postgres `NUMERIC` serialises
as a decimal string, and parsing to float would reintroduce exactly the rounding
error the column type avoids.

`request()` in `lib/api.ts` now omits `Content-Type` for `FormData` — forcing
`application/json` strips the multipart boundary and the server can't parse the
upload at all.

`next.config.ts` allow-lists the blob host for `next/image` from
`NEXT_PUBLIC_IMAGE_HOST`, since the storage account differs per environment.

### Two things that broke

**`ADD COLUMN ingredients JSONB NOT NULL` failed** against 13 existing rows. The
model's `default=list` is Python-side and never reaches the ALTER. The migration
adds a `server_default` then drops it, so the application stays the only thing
deciding a new row's contents.

**`azure-storage-blob`'s async client needs `aiohttp`**, which is not one of its
declared dependencies — uploads 500'd with `ImportError` until it was installed.

### Seed

All 13 items get ingredients and tags derived from their existing descriptions.
**Macros are deliberately left null.** Inventing calorie counts for real dishes
produces authoritative-looking numbers that are simply made up.

### Verified

Upload of a 2400×1600 JPEG carrying EXIF GPS returned a 1000×667 WebP,
135 KB → 14 KB, **EXIF and GPS empty**, publicly fetchable with
`cache-control: immutable`. A text file renamed `.jpg` → 422; a 6 MB file → 413;
unauthenticated → 401. Replacing an image, deleting an image, and deleting an
item each left **zero orphaned blobs**.

In Chrome: uploaded a photo, set 312 kcal / P 18.5 / C 9.2 / F 22.4, added a
tag, saved, and confirmed all of it survived a full reload. `tsc`, `eslint`,
`next build` clean. `simulate.py` still prints ₹480.

### Left behind

Paneer Tikka has a **red test-fixture image** on it from verification. Remove it
with the Remove button in its edit dialog.

---

## 17. Intent router (built 2026-08-17)

Decides **which model answers each message**. It never answers one — callers
take the decision and dispatch themselves. Lives at `backend/app/router/`, with
its own [README](backend/app/router/README.md).

```python
from app.router import route
(await route("rendu chicken biryani add cheyyi")).as_contract()
# {"intent": "simple_cart_add", "model": "phi-4-mini",
#  "confidence": 0.99, "complexity": "simple"}
```

### Models

Three Azure deployments on `nokvoprod`, each at its family's full 20-unit quota:

| Tier | Model | Deployment |
|---|---|---|
| simple | phi-4-mini | `Phi-4-mini-1` |
| normal | mistral-small | `mistral-small` |
| complex | deepseek-flash | `deepseek-v4-flash` |

Plus `text-embedding-3-small` (120 units) for the semantic tier. **No Qwen, no
Llama.** The old Qwen-based `model_router.py` at the repo root is untouched —
it belongs to the stdlib App Review demo (§4) and is a different thing entirely.

### Three tiers, cheapest first

`fastpath` exact-match cache (~32% of traffic, free) → `embedding` kNN over 389
multilingual exemplars (~64%, ~50ms) → `llm` phi-4-mini structured labelling
(~4%, ~500ms). The LLM tier runs only when the kNN tier is unsure or the
message looks multi-ask — kNN returns one intent by construction and
structurally cannot see a second.

The fast path is a **cache, not a classifier**: it matches whole normalized
messages against strings a human already labelled, so it can't generalise or
invent a label. No code path anywhere maps a keyword to an intent.

### Config, not code

`backend/app/router/routing.json` is the single source of truth — 36 intents,
tier defaults, thresholds, multi-intent weights. Repointing an intent is an edit
plus a restart. It is **validated at load**: unknown intent, missing intent,
undeclared model or inverted thresholds all fail startup loudly, because a
silent fallback routes traffic wrong for weeks before anyone notices.

### Escalation rules do not stack

Low confidence, multi-intent breadth, and language gaps each contribute at most
one tier, combined by taking the highest — not by summing. Multi-intent is
*scored* rather than maxed, so "best biryani under ₹500, add two, what did I
order last time" stays on Mistral instead of defaulting to the priciest model.

**Language never moves the model.** It's detected, recorded, and ignored unless
`language_capability` declares a model weak — and that list ships **empty**,
because per-model Telugu/Hindi quality is unmeasured and guessing would
silently inflate cost.

### Measured, not asserted

| | |
|---|---|
| Offline suite | 186 tests, 0.08s, no network — gates every commit |
| **Live accuracy, unseen phrasings** | **92%** (45/49) |
| Live accuracy, overall | 94% · intent 99% |
| Telugu / Tenglish / Hinglish | 100% / 100% / 94% |
| Latency p50 / p95 | 490ms / 2.9s |

The eval harness separates **seen** (verbatim exemplar) from **unseen** cases,
because some golden entries are also exemplars and scoring those measures
recall, not generalisation. Unseen is the number to trust.

The first live run scored **72%**. Three real bugs it surfaced:

1. **phi-4-mini returned `unknown` at confidence 0.95** for plainly
   classifiable messages, and that shrug then beat a correct embedding answer
   and routed to deepseek. `unknown` is now capped below the low threshold and
   can never override a real classification.
2. **Confidence penalised intent ambiguity instead of routing ambiguity.**
   Being torn between `ingredient_question` and `dietary_question` is harmless —
   both are phi-4-mini — but it dragged correct simple intents onto deepseek.
   The margin penalty now applies only when the runner-up routes *elsewhere*.
3. **Thin exemplar coverage** in Hindi and Telugu for several simple intents.
   Fixed by adding phrasings, not by loosening thresholds.

Those three took it 72% → 94%, and cut LLM-tier usage from 28% to 4%.

### Known limits

- Tier 2 is only **best-effort deterministic** (temperature 0, closed schema,
  but still a model). Tiers 0 and 1 are fully deterministic and handle ~96%.
- The classifier **shares phi-4-mini's 20K TPM** with traffic routed to it.
  Fine at current volume; watch for 429s.
- On **total classifier failure** the router returns `deepseek-flash` — safe for
  quality, expensive during an outage. `failure.on_classifier_failure` changes it.

---

## 18. Router index on pgvector (2026-08-17)

The router's exemplar index moved from a `.npz` file to Postgres. Container
Apps replaces its filesystem on every deploy, so the file cache meant
re-embedding all 389 exemplars on each cold start and holding a duplicate copy
in every replica's memory.

| | |
|---|---|
| Extension | `vector` **0.8.2** on `nokvo-dine-pg-test` |
| Table | `exemplar_vectors` — fingerprint, intent, text, `vector(1536)` |
| Index | HNSW, `vector_cosine_ops` |
| Build | `python -m app.router.build_index [--prune]` |

**No restart, no downtime.** `azure.extensions` is a *dynamic* parameter
(`isDynamicConfig: true`), so allow-listing `vector,pg_diskann` applied live.
The earlier plan warned a restart would be needed; that was wrong. Note also
that `pg_diskann` is allow-listed but not created — only `vector` was. HNSW is
right at 389 rows; revisit diskann past ~100k.

**The kNN deliberately reproduces the old numpy semantics**: top-k nearest
*exemplars*, then the best similarity per intent among them. The obvious
`DISTINCT ON (intent)` across the whole table would give every intent its best
neighbour and change what "runner-up" means — shifting the confidence
distribution the thresholds are tuned against.

**`fingerprint` makes a stale index impossible.** It hashes the exemplar set
plus the embedding deployment, so editing `exemplars.py` orphans the old rows
rather than silently serving them. Builds are build-then-switch, never
update-in-place, so a half-finished build cannot serve traffic.

### Two defects in the generated migration

Autogenerate emitted `pgvector.sqlalchemy.vector.VECTOR(...)` **without
importing pgvector** — a `NameError` on any clean checkout. It also omitted
`CREATE EXTENSION`, which would fail on a fresh database since the column type
does not exist until the extension does. Both are patched into the revision, so
it now runs unattended.

### Verified

Build is idempotent — the second run made **zero** embedding calls. 186 offline
tests still green (they stub the embedder, so a break would have meant the
abstraction leaked). Live eval **unseen accuracy 96%**, overall 97%, intent 99%
— the gate was "must not regress from 92%". Cold process answers correctly with
no exemplar re-embedding; orphaned `.npz` files deleted.

---

## 19. Chat dispatcher + measured language capability (2026-08-17)

Closes the last two gaps from `NEXT.md`: the router now has a consumer, and
`language_capability` is populated from measurement instead of assumption.

### C — `POST /api/chat`

`app/chat/` takes a routing decision and calls the chosen deployment. The
dependency runs **one way** — chat imports router, never the reverse — which is
what makes "the router must not call the answering model" structurally true
rather than a convention. A test asserts no router module imports `app.chat`.

Streams the Vercel AI SDK UI message-stream protocol, so the Next.js frontend
(§3) can consume it with `useChat`. The routing decision is emitted as the
**first** event, before any token, so the UI can show which model is answering
while it streams. A `data-served` event at the end reports which deployment
actually answered — that diverges from the decision whenever a 429 forced a
fallback, and the divergence is the thing worth alerting on.

**429 escalates one tier up, not down.** Each family has its own quota pool, so
the tier above is the one with headroom; retrying the same deployment just hits
the same exhausted bucket. Fallback is bounded to one step — walking the whole
ladder would turn a quota problem into a bill problem.

⚠️ The wire format is verified server-side (well-formed SSE, correct ordering)
but **not against a live `useChat` client** — nothing consumes it yet. Check the
event names against the installed `ai` package when wiring the UI.

### B — what the language measurement actually found

`tests/eval/language_eval.py`, 3 models × 5 languages, three checks: script
fidelity (objective), invented-prices (objective), fluency/on-topic (judged by
deepseek-flash).

| Model | Clean |
|---|---|
| phi-4-mini | **0/5** |
| mistral-small | 4/5 |
| deepseek-flash | 5/5 |

**The headline finding is not a language gap.** phi-4-mini failed on-topic in
**English** — it answered "what time do you open?" with *"As an AI, I don't have
a physical presence."* It also invented rupee price ranges in hi-en despite a
system prompt forbidding it, and answered a cart request with a recipe.

Those reproduce in English, so they are **grounding and instruction-following
failures, not language failures.** `language_capability` cannot fix them, and
escalating by language would be the wrong lever and would disable the cheap tier
entirely. The real fix is restaurant facts in the prompt — the context engine,
which is out of scope here. **Treat this as a blocker on phi-4-mini serving
simple intents in production**, independent of language.

### What was written into config, and what wasn't

**Acted on — `phi-4-mini: ["te"]`.** Telugu replies mixed Devanagari, Telugu
*and Tamil* script in a single sentence. Severe and unambiguous enough to act on
at n=1.

**Not acted on — `mistral-small` / te-en.** One garbled Tenglish reply with
invented words. Real, but n=1, and flagging it would contradict an explicit spec
example (*"naku spicy kakunda something suggest cheyyi"* → MISTRAL) and push all
Tenglish normal-tier traffic to deepseek. One sample does not justify that cost
against a documented product decision. Re-measure with more samples.

### The multilingual guarantee, restated

It was "every language routes identically". That is now false by design, so the
test encodes the precise rule instead: **every language with no measured gap
routes identically, and a measured gap may only ever escalate, never
downgrade.** Anything weaker would let language quietly become a routing input;
anything stricter would forbid acting on evidence.

### Verified

201 offline tests green. Routing eval back to **92% unseen / 94% overall** after
correcting 5 Telugu golden labels that still encoded the pre-measurement policy
— the drop to 86% was stale labels, not a router regression. `/api/chat` streams
correctly in Telugu script, English and Hinglish, routing simple→phi-4-mini and
complex→deepseek. `simulate.py` still prints ₹480.

---

## 20. Intent router v5 — the taxonomy was never explained to the model (2026-08-17)

### The finding

The prompt listed **36 intent names and defined 4 of them** — the cart intents,
added during the Phase 2 cart work. The other 32 were bare labels. Nano was
being asked to pick from a vocabulary it had never been given the meaning of.

That is not a model limitation, and it showed up as a specific, measurable
shape in the v4 results:

| symptom | v4 measurement |
|---|---|
| `general_restaurant_question` false positives | **100**, precision **25.9%** |
| allergen / dietary / ingredient collapsing together | 35 errors |
| `simple_confirmation` recall | 44.9% — the worst intent |
| `reorder_request` misread as `unknown` | 9 |

`general_restaurant_question` had become an **uncertainty sink**. Its real
meaning is narrow — parking, table booking, catering, payment, offers, combos —
but with no definition it collected whatever the model could not place, which
was overwhelmingly short, vague and non-English messages.

Proof that the sink was structural rather than about that one label: when
`unknown` was first defined permissively, the *same messages* moved from
`general_restaurant_question` into `unknown` almost intact. The label changed
and the behaviour did not. An underdefined intent becomes wherever uncertainty
is permitted to drain.

### What changed — prompt only, no routing logic

- **A definition for every one of the 36 intents**, grouped by topic. Grouping
  by *complexity tier* was rejected deliberately: it teaches the model to pick a
  difficulty first and an intent second, which is how `complex_` labels landed on
  two-constraint requests.
- **Deciding rules for the seven boundaries that actually generated errors** —
  allergen vs dietary vs ingredient, comparison, stating-a-preference vs asking,
  order history, confirmation, ask size, ask count.
- **Few-shots 13 → 43.**

The definitions are keyed off `Intent` and `assert`ed complete at import, so
adding an intent to the taxonomy without defining it fails at startup instead of
shipping another undefined label.

### Results — same 1,500 cases, nothing in the dataset touched

| run | change | overall | **unseen (primary)** |
|---|---|---|---|
| v1 | embedding-first | 51.5% | 45.0% |
| v2 | LLM-first inversion | — | 62.3% |
| v4 | Phase 1 unknown + Phase 2 cart | 70.7% | 66.8% |
| **v5** | complete taxonomy + boundary rules | **80.8%** | **78.2%** |

Biggest movers: **complex tier 54.1% → 82.5%** (+28.5), normal 66.7% → 82.8%
(+16.1), Hinglish 67.3% → 82.9% (+15.6). 302 cases fixed against 151 broken.
Classifier failure rate 0.0% throughout.

Routing-equivalent accuracy — right *model*, possibly wrong label — is **86.9%**,
reported separately and deliberately kept out of the headline. It is a
cost measure, not an understanding measure.

### The v5 regression, and what it actually proves

`unknown` precision **fell to 41.5%** while recall rose to 72.6%, and
`simple_cart_update` lost 14 net. One cause explains both:

```
"make it one"        -> unknown      (truly simple_cart_update)
"full plate kar do"  -> unknown      (truly simple_cart_update)
"wo wala daal do"    -> unknown      (truly simple_cart_add)
"isme kya kya hai"   -> unknown      (truly ingredient_question)
"rate cheppu"        -> unknown      (truly item_price)
```

Every one leans on a pronoun or an elided object. The v5 rule said `unknown`
means "points back at something earlier and names nothing identifiable of its
own" — which describes these **exactly**. The rule was being followed correctly
and producing wrong answers, because the classifier has no cart to resolve "it"
against. 15 of 86 false `unknown`s were `simple_cart_update` alone.

The distinction that was missing: **an unresolvable REFERENT is not an
unidentifiable OPERATION.** "make it one" is a quantity change whatever "it" is.
v6 labels the operation and lets the assistant resolve the reference afterwards.

This is the strongest available argument for feeding **cart and order state**
into the classifier. Today's rules asserting that "same as last time" is a
reorder and "make it 3" is a cart update are assumptions the classifier cannot
verify — correct on this dataset, unverifiable in production. State would turn
them into determinations.

### A leakage incident worth recording

Seven few-shots and six prose examples were **benchmark holdout messages**.
Candidates from the second authoring pass had been split-checked; the first pass
had not. Nothing at runtime would ever have surfaced this — it would simply have
inflated the primary metric while looking like generalisation.

`tests/test_prompt.py` now enforces it permanently, for few-shots **and** quoted
prose, with a one-word allowlist (`hello`, inside the *definition* of `greeting`)
that has to be justified in writing to exist. Prose is checked against *quoted*
strings rather than by substring search, because short holdout messages like
"hai kya" occur inside longer legitimate dev-derived sentences and flagging
those would make the test noise instead of a guard.

Still missing: **near-duplicate** detection. Exact matching does not catch
"anna rendu biryani add cheyyi" against "anna two biryanis add cheyyi". The
existing pgvector exemplar index can do this with a cosine threshold, without a
new dependency.

### Three infrastructure facts this surfaced

- **Azure's TPM limiter charges `prompt + max_completion_tokens`**, not tokens
  actually used. Concurrency 8 overran 850K TPM at a 5.2K-token prompt. Nano's
  capacity cannot be judged from the prompt size alone.
- **95% of the prompt is served from Azure's automatic prompt cache**
  (4,864 of 5,134 tokens). The 3× prompt growth costs far less than 3× in money;
  it costs full price in *throughput*, which is why nano went 200 → 850 units.
  Quota allocation itself is free on GlobalStandard — billing is per token.
- **Measured completions are 35 tokens against a 400 budget**, so roughly 7% of
  the limiter's per-request charge is headroom now known to be unnecessary.

### Open

- Prompt is **6.5K tokens** and 52 few-shots. Definitions earned more than
  examples did (the four definition fixes recovered more than the eight added
  few-shots), so the pruning should come out of the few-shot list.
- The long tail is now dataset *convention* rather than comprehension —
  single-word price queries, colloquial greetings, genuinely underdetermined
  messages like "cheppu". Encoding these one at a time is fitting, not
  understanding, and is the point to stop adding rules.
- Tenglish (`te-en`) remains the weakest language at 69.0% against Telugu
  script's 83.1%. Phase 3 — a dedicated Tenglish adversarial set — is still not
  started.

---

## 21. The execution layer: persistent cart, resolver, idempotency (2026-08-18)

### Why

The router could recognise `simple_cart_remove` at 65.9% and `simple_cart_update`
at 82.0%. **Neither operation existed.** `add_to_cart()` was the only cart
mutation in the codebase; there was no remove, no quantity change, no clear, and
the cart itself was a module-level `SESSIONS` dict in the demo agent — lost on
restart, invisible to a second replica. 226 of the 1,500 benchmark cases (15%)
were operations nothing could perform.

The router was the best-measured component of a pipeline whose next two stages
did not exist.

### What was built

| Layer | Module | Role |
|---|---|---|
| Schema | `app/models/cart.py`, `app/models/messaging.py` | `carts`, `cart_items`, `processed_messages`, `diner_sessions` |
| Service | `app/cart/service.py` | the ONE owner of cart state and cart arithmetic |
| Commands | `app/cart/commands.py` | proposals (model may produce) vs commands (executor accepts) |
| Resolution | `app/cart/resolver.py` | "make it one" → a specific line, or a refusal |
| Reconciliation | `app/cart/reconcile.py` | cart state corrects the classifier, deterministically |
| Orchestration | `app/cart/pipeline.py` | the single path from message to mutation |
| Idempotency | `app/cart/idempotency.py` | a DB constraint, not a memory dict |
| Transport | `app/api/diner.py`, `nokvo_client.py` | how the stdlib agent reaches all of it |

Migration `142ba8a49ebd`, applied. Autogenerate afterwards produced an empty
revision, confirming no drift.

### The safety properties, and how they are enforced

**The LLM cannot supply a price.** Not "is rejected if it does" — *cannot*. No
type in `app/cart/commands.py` has a price field, so an invented price is
unrepresentable. `CartService` reads `menu_items.price_paise` on every write.

**The LLM cannot supply a menu id.** `CartProposal` carries the diner's *words*;
only `ReferentResolver` produces an id, and only from the real menu.

**Ambiguity never mutates.** The executor is reachable only with a `Resolution`
whose outcome is `resolved`. Two biryanis and "make it one" produces a question
naming both, never a guess.

**A duplicate delivery cannot mutate twice.** `processed_messages.provider_message_id`
is UNIQUE and `claim()` *inserts and lets the database refuse* rather than
checking first — the check-then-act window is exactly where two replicas both win.

**Destructive operations are gated.** `CART_CLEAR` always requires confirmation,
even when the reference is unambiguous, because it has no cheap undo.

Constraints verified against real Postgres in `tests/cart/test_postgres_constraints.py`
(skips without `DATABASE_URL`): partial unique index allows exactly one active
cart per diner while preserving history, `quantity >= 1`, unique `(cart, item,
variant)`, `ON DELETE RESTRICT` on a menu item in a live cart.

### Reconciliation — fixing router errors without touching the router

The end-to-end benchmark's 17 failures were **15 classifier errors and 0
executor errors**. Editing the classifier prompt was the wrong response: it is
non-deterministic (19% of labels change between identical runs; accuracy spreads
3pp per 100 cases), so any edit needs a full 1,500-case re-benchmark and still
only shifts probabilities.

All 15 were correctable from **cart state**, which the classifier cannot see.
`app/cart/reconcile.py` applies four rules *after* routing:

```
A  add → update    named item already in cart + quantity + no add verb
B  none → add      desire verb + no question + no negation + one menu match
C  none → remove   removal verb + names exactly one cart line
D  cancel → remove a cancellation naming a CART LINE (not the order)
```

Nothing under `app/router/` changed — enforced by `tests/test_router_isolation.py`,
which forbids the router importing `app.cart`. That is why the 1,500-case router
benchmark cannot move: the dependency only points one way.

### Results

201-case end-to-end benchmark, real router, real Postgres, nothing mocked:

| Metric | pre-reconcile | **after** |
|---|---:|---:|
| **Final cart-state accuracy** | 91.5% | **98.1%** |
| Executor correctness | 94.7% | **100.0%** |
| Referent resolution | 98.3% | 98.4% |
| Command extraction | 88.3% | 96.4% |
| Missed mutation | 11.3% | **3.8%** |
| **Spurious mutation** | 0.0% | **0.0%** |
| **Ambiguous-op safety** | 100% | **100%** |
| Non-mutating (74 cases) | 100% | **100%** |
| p50 / p95 latency | 2569 / 3485ms | 2712 / 3923ms |

On the identical 201 cases: **91.5% → 98.0%**. The set later grew to 213 with 12
adversarial twins for Rule B (`"chicken biryani hai kya"`, `"i dont want chicken
biryani"`) which must never mutate — all 12 pass, and the 74-case `non_mutating`
group holding at 100% is the release gate for Rule B.

### Five bugs the end-to-end run caught that unit tests did not

Each is now a regression test.

1. **Dish substitution.** Any-word-overlap matching made "add 2 mutton biryani"
   add *Chicken Biryani*. Removed the overlap pass: every word the diner says
   must appear in the item's name, or we refuse.
2. **`"dal"` was both a stopword and a dish** (Dal Makhani), so "remove the dal"
   resolved to nothing. `test_no_stopword_is_a_dish_word` asserts against the
   real menu.
3. **Digit stripping broke "Chicken 65"** → "chicken", matching Butter Chicken too.
4. **A dish with a number hijacked a cart line.** "chicken 65 chahiye" set
   *Chicken Biryani* to 65, because Rule A matched against cart names alone and
   the numeric rule dropped the disambiguating "65".
5. **An empty token set matched everything.** "reduce it to 1" reduced to `{"1"}`,
   then to `{}`, and `set() <= anything` is True — so it matched every line and
   deleted the only one.

Note what (4) and (5) have in common: both produced a *wrong mutation*, and
neither shows up in the spurious-mutation metric, which only counts cases
expected not to mutate. Final cart-state accuracy is the metric that catches
them, which is why it is the headline.

### One source of truth

`agent.py`'s `add_to_cart()` and `cart_totals()` no longer compute anything.
Cart state is Postgres; the session holds a cache refreshed from every API
response. The agent stays stdlib-only via `nokvo_client.py` (`urllib.request`),
and has **no local fallback** — an unreachable backend raises, because a local
cart is the bug being removed and it would fail silently, taking an order the
kitchen never sees. `simulate.py` still prints **₹480**, now sourced from the
database.

The keyword router in `agent.py` is gone. `IntentRouter` is authoritative;
`classify()` became `extract_recommendation_filters()`, which extracts veg/spice/
party-size and decides nothing. Only `opt_out` stays local — it is a legal
obligation that must work when the backend is down.

### Known limitations

- **Indic-script dish names do not resolve.** "रेंडु गुलाब जामुन" cannot
  token-match "Gulab Jamun". These are the only 2 non-router failures left, and
  the fix is a `menu_item_aliases` table, not fuzzier matching.
- **`order_modification`, `simple_cancellation_request`, `reorder_request` return
  `NOT_SUPPORTED`.** They need an OrderService that does not exist. Mapping them
  to a cart operation to look complete would be confidently wrong.
- **The router prompt in production is v7**, whose full 1,500-case score is
  unmeasured — v6 scored 83.6% unseen and v7 changed only multi-intent counting.
- **`/api/diner/*` fails closed**: unset `DINER_API_KEY` returns 503, never open.
- p95 latency is ~3.9s, dominated by the nano classification call. Unoptimised on
  purpose — the fast path was not restored, because safety came first.

### Verified

**~400 offline tests green** (236 pre-existing + ~165 new), 7 Postgres tests
green against Azure and skipping cleanly offline. End-to-end safety checks over
real HTTP: unavailable dish refused not substituted, ambiguity refused with both
candidates named, clear gated then executed, 5 identical deliveries → 1 mutation,
an injected price ignored in favour of the menu's, a question leaving the cart
untouched.

---

## 22. OrderService + Azure Event Hubs over Kafka (2026-08-18)

### Why

**Orders were vanishing.** `agent.py:place_order` minted an `ND######` code and
stored the order in a module-level `ORDERS = {}` dict. A diner was told "Order
confirmed" and shown a total; the order then existed only in one process's
memory — gone on restart, invisible to a second replica, and never in the
console the restaurant actually watches. The `orders` table held nothing but 8
seeded demo rows. Same class of bug as the in-memory cart, worse consequences: a
lost cart is an annoyance, a lost order is food nobody cooks.

Second, event-driven was chosen deliberately and up front, so kitchen displays,
analytics, notifications and delivery tracking can attach later without touching
the ordering code.

### Architecture decision: transactional outbox, not dual-write

**An order is placed by writing Postgres. Publishing is a consequence, never a
precondition.**

Publishing inline is broken in both orderings — crash after the INSERT and the
event is lost; publish first and you announce an order that does not exist. It
also makes order placement fail whenever the broker is unreachable, and no
messaging feature is worth that.

So the order rows and the outbox row are written in **one transaction**, and a
relay publishes afterwards. Event Hubs can be down for an hour with zero
customer impact and zero data loss. The cost is exactly-once: delivery is
**at-least-once**, and consumers dedupe on `event_id` — the same discipline
`processed_messages.provider_message_id` already applies to inbound WhatsApp
deliveries, now at both edges of the system.

```
place_order()                    relay                    consumer
  BEGIN                            │                          │
  INSERT orders + order_items      │                          │
  INSERT outbox_events         ────┤                          │
  cart -> status=ordered           │                          │
  COMMIT  ◄── one atomic unit      │                          │
                                   ├─ FOR UPDATE SKIP LOCKED  │
                                   ├─ produce key=restaurant ─►│
                                   └─ mark published          └─ dedupe, project
```

### Infrastructure (provisioned)

| | |
|---|---|
| Namespace | `nokvo-dine-events`, **Standard**, Kafka enabled, `centralindia` |
| Hub | `nokvo.orders`, 4 partitions, 24h retention |
| Auth | `nokvo-producer` (Send only), `nokvo-consumer` (Listen only) |
| Secrets | `event-hubs-send-connection-string`, `event-hubs-listen-connection-string` in `nokvo-dine-kv-82cdcc` |

Co-located with Postgres rather than with the AI services in southindia, because
the relay reads the outbox. **Standard tier is required** — Basic has no Kafka
surface. Least-privilege rules rather than `RootManageSharedAccessKey`, which
could delete the hub if leaked.

`aiokafka`, not `confluent-kafka`: the app is asyncio throughout and
`confluent-kafka` is a synchronous C client needing thread-pool bridging.
`azure-eventhub` was rejected because it speaks AMQP, and Kafka was the
requirement.

### Event contract

One hub. Fragmenting early is how you get topics nobody consumes.

```json
{"event_id": "uuid", "event_type": "order.placed", "schema_version": 1,
 "occurred_at": "...", "restaurant_id": 1, "aggregate_type": "order",
 "aggregate_id": "ND549054", "payload": {...}}
```

`order.placed`, `order.status_changed`, `order.cancelled`. **Partition key is
`restaurant_id`** — Event Hubs preserves order within a partition, and
per-restaurant ordering is what a kitchen display needs. Money stays integer
paise onto the wire.

### Fail-safes

- **Unset connection string selects `LogPublisher`**, not an error. A missing
  secret must never stop a restaurant taking orders.
- **A relay that cannot start does not stop the API booting** — that would take
  ordering down to protect a downstream feature.
- **A publish failure stops the batch**, so later events never overtake earlier
  ones and defeat the partition key.
- **A permanently unpublishable event becomes `failed`, never deleted.** A gap
  in the stream should be findable.
- **Order status transitions are a table**: a completed order cannot be
  cancelled, and setting the same status twice emits nothing.

### Verified end to end

| Check | Result |
|---|---|
| Real Kafka publish to Event Hubs | ✅ SASL_SSL/PLAIN on :9093 |
| Order via `POST /api/diner/order` | `ND789127`, ₹606, in Postgres |
| Consumer projection matches writer | totals and status identical |
| At-least-once dedup | re-read 2 events → **0 new rows, 2 duplicates** |
| Broker down | order succeeds, event queues, publishes on recovery |
| Failed outbox write | **no order row, no items, no event** — cart survives |
| `simulate.py` | **₹480**, order `ND549054` now durable in Postgres |
| Relay tick failures after pre-ping | 0 |

### Two bugs found by running it, not by testing it

1. **`aiokafka` requires an explicit `ssl_context` for SASL_SSL** — it will not
   build a default. Only surfaced on the first real connection attempt.
2. **Azure Postgres closes idle connections**, so the relay's polling loop got a
   dead pooled connection and logged `connection is closed`. Fixed with
   `pool_pre_ping=True` and `pool_recycle=1800` in `app/core/db.py` — a
   whole-application fix, not a relay one.

Also fixed durably: Alembic autogenerate renders a custom type as
`app.models.outbox.GUID()` **without importing it**, so the migration died with
`NameError`. The same defect the pgvector `VECTOR` type caused earlier.
`alembic/env.py` now has a `render_item` hook that adds the import for any
project-defined type, so it cannot recur.

### Concurrency across restaurants — measured, and one bug fixed

Verified on the live hub with 8 restaurants x 3 events:

| property | result |
|---|---|
| One restaurant's events always share a partition | **8/8 stable** — ordering guaranteed |
| Different restaurants spread across partitions | **4 of 4 partitions used** — consumers parallelise |
| One restaurant failing blocks another | **fixed** (see below) |

The relay originally stopped the entire batch on the first publish failure,
justified in a comment as preserving ordering. It preserved *global* ordering,
which was never required, and the real cost was that **one restaurant's broker
problem stalled every other restaurant on the platform** — a tenant isolation
failure. A probe with restaurant A failing showed B's event never even attempted
(`attempts=0`).

The relay now blocks only the failing **partition key**: that restaurant's later
events wait so its ordering survives, and every other restaurant keeps flowing.
Re-probed with A down: B and C published, A pending.

### Multi-relay ordering: a per-restaurant advisory lock

`FOR UPDATE SKIP LOCKED` stops two relays taking the same **row**. It does not
stop them taking **different rows of the same restaurant** — relay A publishing
event 1 while relay B publishes event 2 reorders that restaurant's stream, which
is exactly what the partition key exists to prevent.

`OutboxRelay._owns` takes `pg_try_advisory_xact_lock(namespace, restaurant_id)`
before draining a restaurant, making the unit of concurrency the restaurant
rather than the row. Relays parallelise across restaurants and serialise within
one.

Three deliberate choices:

- **`try` rather than the blocking form** — a relay that cannot get a lock moves
  on to other restaurants instead of waiting on one.
- **`_xact_`, transaction-scoped** — released on commit *or* rollback, so there
  is no unlock path to forget and a crashed relay frees its locks when its
  connection drops.
- **Two-argument, namespaced** (`0x4E4B564F`) — a different keyspace from the
  one-argument form, so an unrelated component locking on a bare restaurant id
  cannot block the relay. Tested.

Proven against real Postgres with genuinely separate sessions
(`tests/orders/test_relay_postgres.py`, skips without `DATABASE_URL`): two
relays racing one restaurant → exactly one drains it, in order; three relays over
six events → six distinct publishes, none duplicated; a held lock refuses the
same restaurant and grants a different one; locks release on both commit and
rollback.

One test in that file initially passed for the wrong reason: it seeded events
with `restaurant_id = NULL`, which collapses every partition key to `"none"`, so
the "parallelise across restaurants" case was silently a same-restaurant case.
It now creates two real restaurant rows, and a separate test exercises the lock
semantics directly rather than inferring them from relay throughput.

### Known limitations

- ~~Per-restaurant ordering holds for one relay instance.~~ **Fixed** — see
  "Multi-relay ordering" below.
- Event Hubs Standard bills ~1 TU hourly whether or not anything flows.
- 24h retention. Long-term replay needs Capture to Blob.
- `order_modification` and `reorder_request` still return `NOT_SUPPORTED`. This
  covers placement, status and cancellation only — modification needs its own
  rules about what may change once the kitchen has started.
- The relay lives in the API process. It shares nothing with the request path
  except the database, so moving it out is a deployment change.

### Deployment

```
alembic upgrade head                          # f98ee6edd5e6
EVENT_HUBS_CONNECTION_STRING=<send key>       # unset ⇒ log-only, orders still work
DINER_API_KEY=<shared secret>                 # unset ⇒ /api/diner/* returns 503
python -m app.events.consumer                 # optional projection consumer
```

---

## 23. Live WhatsApp path; demo scaffolding removed (2026-08-18)

### What was removed

`simulate.py` and `model_router.py` — the demo runner written to rehearse the
App Review screencast, and the local keyword/Qwen classifier it drove. Both were
already bypassed: routing moved to the backend's `IntentRouter`, and the
`ORDERS` dict `simulate.py` exercised no longer exists.

**No Meta configuration was touched.** The `NOKVO Dine` App Review submission
(app `1380264684311808`, submitted 2026-08-16) is still PENDING and untouched,
as is the separate `Nokvo` app. Withdrawing a submission loses its queue
position, so that stays an explicit decision.

### What replaced it

`verify_whatsapp.py` drives the **real endpoint** instead of calling
`agent.handle()` directly. It starts `webhook.py` in DRY_RUN, signs each request
with HMAC-SHA256 exactly as Meta does, POSTs genuine
`whatsapp_business_account` envelopes, then reads Postgres to confirm state
actually changed.

```
GET verification returns the challenge / rejects a wrong token
unsigned POST rejected / wrongly signed POST rejected
add -> Postgres     "make it one" -> referent resolution
interactive list reply adds the selected dish
duplicate wamid does not double the cart
a question leaves the cart alone
                                                   10 passed, 0 failed
```

### Two live-path bugs this found

**1. Signature verification failed OPEN.** `verify_signature` returned `True`
whenever `WHATSAPP_APP_SECRET` was unset — and it *was* unset, on an endpoint
already subscribed in Meta and exposed through a public tunnel. Anyone who
learned the URL could forge a `messages` payload and place orders or empty
carts. It now **fails closed**; `ALLOW_UNSIGNED_WEBHOOKS=1` is an explicit,
loudly-logged local-only escape hatch.

**2. `offer_item(sess, item)` called `add_to_cart(wa_id, ...)`** without ever
receiving `wa_id` — a `NameError` on every non-customizable dish added by
tapping a list item, live since the cart rewiring. `simulate.py` walked straight
past it: its script taps `paneer_butter_masala`, which *is* customizable, so it
took the spice-picker branch where `wa_id` happens to be in scope. The
real-payload verifier caught it on the first run. An AST scan now confirms no
other call has the same shape.

Also fixed: the webhook only caught JSON errors around `handle_payload`. Since
Meta already has its 200 by then, any other exception meant the diner got
**silence** and no retry. It now catches `CartAPIError` and everything else, and
replies "couldn't reach the kitchen system — nothing changed in your cart".

### Hard constraint

With App Review **PENDING**, the Cloud API only delivers to test recipients and
people holding a role on the app. Real diners are gated on Meta, not on this
code. Everything below the API is ready; the queue is what is not.

### To take a real message today

```
WHATSAPP_APP_SECRET=<Meta App Dashboard > Settings > Basic>   # required now
NOKVO_DINER_KEY / DINER_API_KEY=<shared secret>
uvicorn app.main:app                  # backend, from backend/
python3 webhook.py                    # port 8080
ngrok http 8080                       # then set the URL in the Meta webhook config
```

The startup banner now reports which of these are missing instead of implying a
local model still does the routing.

---

## 24. The bot actually speaks now (2026-08-18)

### The gap

Everything under the API was dynamic and the words were not. `Dispatcher` — the
capability ladder that picks mistral-small, deepseek-flash or nano by complexity
— was imported by exactly one module, `app/chat/api.py`, the **console**
endpoint. The diner path never touched it.

So on WhatsApp the only LLM call was the *classifier*: it labelled the message
and never wrote a word anyone read. Replies were templates —
`f"Added {qty} × {name}."`, a fixed `welcome()`, a fixed `faq_answer()`, a
deterministic menu filter. **We routed to a model and then never called it.**
`/api/diner/message` even returned `model` and `confidence`; nothing consumed
them.

### What changed

`app/chat/composer.py` — for every non-mutating intent, the router's chosen
model writes the answer, grounded in a facts block built from Postgres
immediately before the call: the live menu with prices, ingredients,
availability and spice levels; the restaurant's hours, fees, minimum and prep
time; and this diner's current cart with totals.

**The model phrases. The database decides every fact.** Same principle the cart
layer enforces structurally (no command type has a price field); here it is
grounding plus a narrow prompt, because natural language cannot be type-checked.

Two things deliberately stay templated:

- **Cart confirmations.** "Added 2 × Chicken Biryani" is a receipt generated
  from the row that was written. A model rephrasing a receipt can tell someone
  a thing happened that did not.
- **Clarifying questions.** They name the exact candidates the resolver found.

And the WhatsApp affordances stay: the composed text leads, the tappable list or
buttons follow. A list reply resolves to a menu item with no ambiguity at all —
the one path in this system that never needs the resolver.

### Three bugs this surfaced

**1. Nano could not answer at all.** The Dispatcher sent `max_tokens` and
`temperature`; the gpt-5 family rejects both with HTTP 400. The classifier knew
this (`uses_max_completion_tokens`) and the Dispatcher did not — so the
**complex tier had no voice**, and being top of the capability ladder there was
no rung to fall back to. Broken since the tier reassignment. Now per-model in
`routing.json` (`uses_max_completion_tokens`, `supports_temperature`) with tests
asserting any gpt-5 deployment is flagged.

**2. Replies came back in the wrong language.** The router detects the language
and it was going unused — nano answered an English question in Telugu. Now
`decision.language` is passed explicitly.

**3. Romanised registers drifted into Indic script.** Naming the register was
not enough: "biryani entha anna" came back in Telugu script. Constraining the
**character set** works, and a cheap regex verifies it with one bounded retry —
because this is the same run-to-run variance measured on the classifier, and a
prompt cannot make it deterministic. Measured 8/8 after the retry.

### What it sounds like now

```
whats good for two people, something vegetarian?   -> nano
  For two people with something vegetarian, our popular picks are Paneer
  Butter Masala (₹340) and Dal Makhani (₹260) for main...

मुझे कुछ तीखा चाहिए                                 -> nano
  तीखा पसंद है तो आप हमारी Chilli Mushroom (₹240) या Veg Kolhapuri (₹290)...

biryani entha anna                                 -> deepseek-flash
  Chicken Biryani ₹380, anna. Dum-cooked basmati, raita kuda vastundi.

whats my total                                     -> nano
  మీ కార్ట్ టోటల్ ₹837 (GST ₹38, delivery ₹39 కలిపి).
```

Every price matches Postgres; ₹837 is 2×380 + 38 + 39.

### Cost

p50 rises from ~2.6s to **~4s** on answered questions: one classifier call plus
one generation. Cart mutations are unchanged — still templated, still fast.

### Still open

- **No conversation transcript.** Each message is classified and answered in
  isolation; the composer sees the cart, not what was said two turns ago. This
  is the context work already identified as the next architectural step.
- Script compliance relies on a retry, not a guarantee.

---

## 25. Live WhatsApp test — what a real conversation found (2026-08-18)

A real diner (`917569672503`) messaged the test number and drove the full flow.
Everything from Meta's delivery to the restaurant's Orders page worked, and
three defects surfaced that no offline test had caught.

### The order that proved it

```
ND072622   new   917569672503   ₹380 + ₹19 GST + ₹39 delivery = ₹438
  line     Chicken Biryani ×1, spice=hot
  event    order.placed -> PUBLISHED to Event Hubs, 0 retries
  cart     closed (status=ordered)
  console  visible in NEW ORDERS, no demo badge, Mark completed live
```

Round trip on the first message was 9 seconds, SENT → DELIVERED → READ.

### Three bugs only real traffic found

**1. A keyword pre-check hijacked a Telugu add.**
`"oka chicken biriyani cart ki add cheyandi"` was answered with *"Your cart is
empty."* The view-cart shortcut matched the bare word `cart` **before** the
router ran, so an ADD became a VIEW. Precisely the second-classifier failure
documented in §21 — and self-inflicted. Those two UI words are now matched only
*after* the router declines the message.

**2. WhatsApp is not markdown.** The composer emitted `**Paneer Butter Masala**`,
which reaches the phone as literal asterisks. Fixed in the prompt and, because a
prompt is not a guarantee, normalised deterministically (`**x**` → `*x*`,
`- ` → `• `).

**3. Transliteration.** `"chicken biriyani"` did not match `Chicken Biryani` —
one letter. For Indic-language diners this spelling variance is the norm.

### The transliteration fix, and why the threshold is 0.70

Fuzzy matching was previously removed for a good reason: any-word-overlap
silently turned "mutton biryani" into Chicken Biryani. So the new pass keeps the
completeness rule — **every** reference token must still find a match — and
relaxes only exact equality. It runs third, after exact and subset, so nothing
that already worked changed.

The threshold was measured against the real menu, not chosen:

| | |
|---|---|
| Lowest true variant (jamun/jamoon) | **0.727** |
| Highest different-word pair (biryani/phirni) | **0.615** |
| Threshold | **0.70** |

`test_the_similarity_threshold_separates_this_menu` re-derives that gap from
`menu.json` and fails loudly if a new dish narrows it — the safety property is a
property of the words, so it is asserted against them rather than assumed.

Verified live: `chicken biriyani …` and `oka gulab jamoon …` both add;
`prawn biryani` still refuses.

### Ports: one backend, one default

The Orders page showed only seeded demo rows while the API was returning all 13
orders. Cause: `frontend/.env.local` targets `localhost:8000`, and the backend
had been running on 8010 all session because a stale server was squatting on
8000. Everything is now on **8000** — the console and the WhatsApp agent read
the same database through the same process.

### Operational notes

- **Restarting the backend logs everyone out of the console.** `SECRET_KEY` is
  unset, so it is regenerated per process and every session cookie dies. Set it
  before anything real; `config.py` already warns at startup.
- A console account `consolecheck` exists for testing, linked to restaurant 1.
- User access tokens last ~2 hours. Every expiry stops *replies* while inbound
  keeps processing, which looks like a hang. A System User token (never expires)
  is the fix and is still outstanding.

### Test counts

455 offline tests, 10/10 on the real webhook path (`verify_whatsapp.py`).

---

## 26. Cross-restaurant taste knowledge graph (2026-08-18)

A diner who told Restaurant A they are vegetarian, dislike mushroom and want
mild food got a generic greeting from Restaurant B the next day. The router has
had intents for exactly this since §17 — `personalized_recommendation`,
`customer_preference_based_request`, `complex_personalized_recommendation` — and
they did nothing personal, because there was no personal data to reason over.

This builds that: a taste graph keyed on the **diner** rather than the
restaurant, fed by what they order and say, read back as grounded facts when
they text a different NOKVO restaurant.

**Shipped dark.** `taste_graph_enabled` defaults `False`. The graph fills up and
the read path stays off — see the blocker at the end of this section.

### This is a deliberate exception to the tenancy rule

[§6](#decided-multi-tenancy) and `app/core/tenancy.py` both say the same thing:
every table is scoped by `restaurant_id`, and a cross-tenant leak is the failure
that would end the Tech Provider relationship. This feature crosses that
boundary on purpose, so the exception is written down rather than discovered
later.

Three things make it defensible, and all three are **structural rather than
promises**:

**1. Only derived attributes cross.** Restaurant B learns "prefers vegetarian,
mild, likes paneer" and gets a shortlist of *its own* menu items. It never
learns which restaurant, which dish, what date, or what amount. There is no
shape of the read API that can return another tenant's rows.

**2. Cross-restaurant sharing is opt-in.** Within one restaurant, tastes are
learned and used with no extra consent — that is plainly inside the relationship
the diner entered by messaging that restaurant to order food. Only the crossing
is gated.

**3. The graph never asserts safety.** Allergen data can suppress a
recommendation; it can never be the basis for telling someone a dish is safe.

### Postgres, not a graph database

A knowledge graph is a data model — typed entities, typed edges, traversal —
not a product category. The traversal here is two hops (diner → taste node →
menu item), volumes are small, and it stays in the same transaction as
everything else. `pgvector` 0.8.2 + HNSW is already installed from
[§18](#18-router-index-on-pgvector-2026-08-17) and gets reused.

`taste_nodes.key` is a **stable string primary key** (`paneer`, `biryani`), not
a surrogate integer, specifically so that reversing this decision later is a
dump rather than an id-mapping exercise.

### Schema — migration `c7a41d9e05b2`

| Table | Role |
|---|---|
| `diners` | **The only table with no `restaurant_id`.** Identity, consent, and a Phase 2 preference vector. |
| `taste_nodes` | The controlled vocabulary. 111 concepts, typed. |
| `taste_node_edges` | Concept → concept. 44 implications. |
| `diner_taste_edges` | Diner → node, **one row per source restaurant**. |
| `menu_item_taste_edges` | A tenant's dish → node. Per restaurant. |
| `preference_signals` | Append-only log of everything that could imply a preference. |

Nothing existing was altered. `diners` joins on `wa_id` as a string rather than
adding a foreign key to `carts`, `orders`, `diner_sessions` and
`processed_messages` — backfilling four live tables to gain a join that string
equality already provides is risk without payoff.

### Consent is a WHERE clause, not a policy

The single most important line in the feature, in `app/taste/graph.py`:

```python
conditions = [DinerTasteEdge.diner_id == diner.id]
if not consented:
    conditions.append(DinerTasteEdge.source_restaurant_id == restaurant_id)
```

Without consent the query is **scoped to the calling restaurant**, so
cross-tenant evidence is not withheld by a later check — it is never fetched.
There is no code path that can forget to check, which is why
`source_restaurant_id` is part of the edge's identity rather than a collapsed
aggregate.

`Diner.shares_across_restaurants` checks the **current** `CONSENT_VERSION`.
Widening what gets shared means bumping it, and every prior agreement lapses
until the diner is asked again — failing closed, the same direction
`require_agent_key` and the tenancy helper fail.

### The vocabulary is closed, and that is the safety property

`app/cart/commands.py` makes an invented price or menu id *unrepresentable*
rather than merely forbidden. `app/taste/vocabulary.py` is the same move for
concepts: `resolve()` returns `None` for anything outside the vocabulary, so a
hallucinated concept produces no edge rather than a wrong one.

It is also mostly not invented. `app/seed.py` already writes `tags` and
`ingredients` on every menu item, and `veg`/`spice` are already structured —
those supply the attribute, ingredient, diet and spice families almost entirely.

**The closedness is what makes the graph transfer at all.** If A could mint
"creamy-ish" and B "extra creamy", the two would never meet.

### Ingredient lists become allergen profiles

No restaurant fills in an allergen field. They do list ingredients, and the
concept edges do the rest: cream → dairy, cashew → tree-nut, flour → gluten.
That is the only reason allergen suppression works on real data.

Suppression is the **only** thing an allergen may do. Allergen nodes are
stripped from `likes` and `avoids` before rendering, so no renderer can put one
in front of a diner, and `PreferenceExtractor` refuses model-inferred allergens
outright — an LLM reading "I had a bad reaction to that prawn curry" must not
form a medical belief.

### Hard constraints filter AFTER scoring, never inside it

A vegetarian whose strongest taste signals are spicy + crispy + hyderabadi must
not be recommended Chicken 65 because the match was strong enough to outweigh
the diet. Diet, allergen and `avoids` edges are a **post-filter over the
candidate set**. A preference may reorder what someone can eat; it may never
widen it.

### Contradiction suppresses rather than resolves

Vegetarian asserted at one restaurant, chicken ordered at another — a shared
family phone is the usual cause. The node is dropped entirely rather than
resolved to the heavier side. For `jain` and `halal` this is a religious
observance, not a preference, and silence beats a confident wrong claim.

### Signals: async, append-only, and off the reply path

**The WhatsApp reply path gains zero model calls.** Producers enqueue in the
transaction they are already committing — `place_order()` writes order + items +
outbox event + signal as one unit — and `PreferenceProjector` drains it in the
background with `FOR UPDATE SKIP LOCKED`, the same idiom as `OutboxRelay`.

| Source | Weight | Needs a model? |
|---|---|---|
| Placed order | 1.0 | No — the dish already carries its edges |
| Stated preference | 0.8 | Yes, off the queue |
| Cart add / remove | 0.3 | No |

**Rows are marked processed, never deleted.** `diner_taste_edges` holds a
collapsed sum, and a sum cannot be un-summed: deleting the log would make the
extractor un-rerunnable and the collaborative phase unbootstrappable. Retention
is bounded at 24 months, and `FORGET ME` hard-deletes immediately.

Each row carries the **same envelope shape as `OutboxEvent.envelope()`**, pinned
by a test, so promoting this log to a `nokvo.diner-signals` topic later is a
publisher swap rather than a reshaping of stored rows.

#### Why a table and not a second Event Hub

The live `nokvo.orders` relay works. `OutboxEvent.partition_key` is hardcoded to
`restaurant_id`, and the advisory lock casts that key to int4 — a wa_id would
overflow it. A diner-partitioned topic means surgery on a working ordering path
for no benefit this feature needs.

### Reads: the model phrases, the database decides

`ReplyComposer._facts()` gains a `DINER PROFILE` block. The shortlist is
computed deterministically from `menu_item_taste_edges` — **the model never
picks the dishes**, the same division [§24](#24-the-bot-actually-speaks-now-2026-08-18)
already enforces for prices and totals.

Scoring is read-time (`weight × 0.5^(age_days/90)`), so there is no batch job and
no stored score that goes stale. Surfaced only above 0.35 with two pieces of
evidence — one inferred mention is not a preference, given the 19% run-to-run
label flip measured in [§20](#20-intent-router-v5--the-taxonomy-was-never-explained-to-the-model-2026-08-17).
A **stated** preference counts from one; "I'm vegetarian" is not an inference.

### The fallback is structural, not conditional

`render_profile()` returns `""` when there is no diner, no consent, or nothing
above threshold, and `_facts()` appends nothing. `test_the_facts_block_is_byte_identical_without_a_profile`
asserts **byte equality** with the feature off — not similarity. A prompt that
is 99% the same is still a changed prompt.

Cart mutation never reads the graph at all. The one added cost on the reply path
is two indexed queries, only for non-mutating intents, behind a 300 ms timeout
that returns `""` on expiry.

### Consent flow on WhatsApp

Asked **after a first completed order**, never on first contact — asking a
stranger for a data permission before they have received anything converts badly
and clutters the one greeting that has to work.

```
[Yes, remember]  →  taste_sharing_consent_at + consent_version
[No thanks]      →  taste_sharing_declined_at, never asked again
FORGET ME        →  hard-delete every edge AND the signal log
```

`declined_at` is a distinct column rather than the absence of `consent_at`,
because "asked and said no" must be distinguishable from "never asked". The
button handler **fails closed**: if the write does not land, the agent says
nothing rather than confirming a permission that was not stored.

### Two defects the live run found that 562 offline tests did not

Recorded because the lesson is about the tests, not the bugs.

**Signals were never committed.** `_enqueue_taste_signals` called `db.add()`,
but `get_session` does not commit on exit and the cart pipeline commits
internally — so the pending row was discarded when the request ended.
`verify_whatsapp.py` reported **10/10 with zero signals in the database**. Order
signals were unaffected because theirs rides inside `place_order`'s own
transaction, which is exactly why the gap was invisible.

The offline suite missed it because every test committed on the production
code's behalf. `test_the_signal_is_committed_not_left_pending` now commits
nothing and fails if the code does not.

**The button path fed nothing.** `/cart/items` had no enqueue at all. On the real
WhatsApp flow most adds arrive through the spice picker and the category list
rather than as free text, so `/message` alone sees a minority of them — the graph
would have been nearly empty in production. The evidence was in the run itself:
three adds, two signals. A tapped button is in fact the *cleanest* signal there
is, with no classifier or resolver in between.

Both fixed and re-verified: 3/3 adds now signal, 25 edges projected.

### Three defects found while writing it

- **`\w` strips Indic combining marks.** `[^\w\s-]` matches Devanagari and
  Telugu *letters* but not their vowel marks, so "पनीर" was mangled before
  lookup and the alias silently half-worked. Caught by the import-time assert in
  `vocabulary.py`, in the style of `taxonomy.py`'s completeness check.
- **`CartOperation.add` is `"CART_ADD"`, and `CartRemove` carries
  `cart_item_id`.** The first signal-enqueue compared against `"add"` and read
  `menu_item_id` off the command — which would have labelled every mutation a
  removal and lost every remove's dish entirely. The id now comes from
  `outcome.resolution`, which is the layer that actually knows.
- **`autoflush=False` hides pending inserts.** `record()` looked up an existing
  edge with a SELECT that could not see its own uncommitted insert, so an order
  expressing one concept twice — which every order does, since dishes share
  concepts — violated the unique constraint and rolled back the transaction.

### Verified

- **562 offline tests** (was 459) + **7 Postgres-only tests** that check what
  SQLite cannot: the columns really are `vector(1536)`, both HNSW indexes exist
  with cosine ops, the pending-signal index is really partial, and a
  cross-restaurant profile transfers through real SQL.
- `tests/taste/test_no_cross_tenant_leak.py` — the load-bearing one. A profile
  built entirely at A renders at B with no A identifier: name, slug, dish names,
  order codes, amounts, dates.
- **Paneer at A → Malai Kofta at B, with no shared dish name.** This is the
  proof the concept layer is doing something a lookup table could not.
- `app/core/db.VectorColumn` makes the taste tables SQLite-compatible so the
  leak test runs on every commit, not only where Postgres is available.
- Migration applied to `nokvo-dine-pg-test`; 111 nodes, 44 concept edges, and
  141 menu edges across restaurant 1's 13 dishes.
- **`verify_whatsapp.py` 10/10 on the real signed webhook path**, twice — see the
  defects above for why the first pass does not count. Three adds produced three
  committed signals and 25 projected edges.
- **The thresholds held on real data, unprompted.** Those three adds were
  Chicken Biryani (non-veg) plus Garlic Naan and Gulab Jamun (veg), which is a
  genuine dietary contradiction. `profile_for` returned `diet=None`,
  `suppressed_conflicts=('non-veg','veg')`, and an **empty** block — nothing
  else cleared `MIN_EVIDENCE=2`. Three casual cart adds are not a taste profile,
  and the scoring said so without any synthetic setup.
- Erasure ran clean against live Postgres via `POST /api/diner/consent`
  (`decision: "forget"`), twice.

### ⚠️ Blockers before the read path is enabled

- **The privacy policy the App Review submission points at must describe
  cross-business preference sharing.** This is not a formality: App Review has
  been pending since 2026-08-16, and this changes what the app does with message
  data. `taste_graph_enabled` stays `False` until it is updated.
- **The consent prompt, its two buttons and `FORGET ME` have not run against a
  real handset.** They are covered by tests, and the erasure endpoint is verified
  against live Postgres, but the WhatsApp leg needs a non-expired token.

  > ⚠️ **This line was wrong, and it was wrong in the direction that hides the
  > problem.** It reads as "written but untested on a phone". They were not
  > written into the WhatsApp path at all: `CONSENT_PROMPT` and its two button
  > ids existed in `consent.py` and were referenced nowhere else in the
  > application. Nothing sent the prompt, nothing handled the buttons, nothing
  > handled `FORGET ME`. Corrected by [§62](#62-consent-moves-to-checkout-and-the-graph-finally-crosses-2026-09-01).
- **The cross-restaurant half is untestable over WhatsApp** with one mapped
  `phone_number_id`. It is covered by `tests/taste/test_postgres_graph.py`
  against the live database instead.
- **The 213-case cart benchmark has not been re-run.** The cart path never reads
  the graph, so it must not move — worth measuring rather than arguing.
- **562 → 564 offline tests** after the two live findings above.

### Not built, deliberately

- **Similar-diner traversal** ("people who like X also like Y"). Most of that
  hop is a *vector* operation, not a graph one: with a diner taste embedding in
  the space pgvector already serves, finding similar diners is one ANN lookup
  and two joins. A graph engine earns its place at path-based reasoning with
  depth and explainability, not at raw similarity. Deferred with a measurable
  trigger — ≥50k diners across ≥2 restaurants, median ≥5 retained signals, and
  **collaborative filtering beating the content-based recommender on held-out
  orders**. If it does not, a graph database buys nothing.
- Two invariants that must hold before any collaborative output reaches a diner,
  written down now because they get bolted on late and wrong: hard constraints
  filter after scoring, and a minimum neighbourhood size (k ≥ 20) so a
  recommendation is never a readable channel into one stranger's order history.
- Phase 2 also raises a **second** consent question — "use my behaviour to shape
  other people's recommendations" is not the permission `CONSENT_VERSION` 1
  describes.

---

## 27. Order lifecycle: status, cancellation, reorder (2026-08-18/19)

[§22](#22-orderservice--azure-event-hubs-over-kafka-2026-08-18) made an order
durable. This makes it *operable*: everything a diner asks about an order after
placing it. Four intents the router classified correctly and the system then
dropped on the floor.

| Intent | Before | Now |
|---|---|---|
| `order_status` | "I'll check" | answered from Postgres, with the real code and prep estimate |
| `simple_cancellation_request` | `NOT_SUPPORTED` | confirmed, then cancelled — or refused with a reason |
| `reorder_request` | `NOT_SUPPORTED` | rebuilds the cart from the last order, straight to checkout |
| `order_modification` | `NOT_SUPPORTED` | cart edit when it is one; otherwise refused |

`OrderService.set_status()` and `.cancel()` already existed and were tested. Most
of this was wiring, one migration, and three business rules.

### Kitchen states — migration `d5b83f1c9a47`

`new / completed / cancelled` made the only honest answer to "where's my order"
*"it has been received"*, right up until it was marked done. Added `preparing`
and `out_for_delivery`.

```
new ──→ preparing ──→ out_for_delivery ──→ completed
 │           │
 └──── cancelled ─────┘
```

**Forward skips are allowed; backwards is not.** Any *later* state is reachable,
not just the next one — a small kitchen that never touches `preparing` must
still close an order in one tap, and `new → completed` was legal before these
states existed. `_ALLOWED` is derived from `LIFECYCLE` rather than written out,
so adding a state cannot leave the table half-updated.

Schema-wise this was only a column widening (`VARCHAR(9)` → `VARCHAR(16)`).
`Enum(native_enum=False)` creates **no CHECK constraint** — verified against the
live database, not assumed — so there was nothing to drop and recreate and no
Postgres enum type to alter.

### Two different cancellation rights

Deliberately two constants, not one:

- `OrderService._CANCELLABLE_FROM` = `{new, preparing}` — what the **system**
  permits, because a restaurant must be able to cancel an order it cannot fulfil
  even after starting it.
- `OrderLifecycle.DINER_CANCELLABLE_FROM` = `{new}` — what a **diner** may do.
  Once the kitchen has committed food, the restaurant bears that cost and gets
  to make the call.

A test asserts the subset relation, so the two cannot drift into agreement by
accident.

### `app/orders/lifecycle.py` — deciding, separately from executing

`OrderService` owns the writes. This owns the question that comes first: which
order does "my order" mean, may this diner cancel it, what would "the usual"
contain. Same split as `CartPipeline` / `CartService` — mixing them puts "did
they mean it?" inside the code that performs the change.

**The rule that matters most: a cancellation request never touches the cart.**
[§21](#21-the-execution-layer-persistent-cart-resolver-idempotency-2026-08-18)'s
`intents.py` has always refused to map `simple_cancellation_request` to a cart
operation; this is the layer that keeps the promise. A diner with no order who
says "cancel my order" and loses their cart has been failed twice.

Confirmation is required, for the same reason `CART_CLEAR` requires it and more
so: a wrong cart is noticed and fixed, a wrongly cancelled order is someone's
dinner.

### `order_modification` refuses, and that is the design

Cancel-and-replace was considered and rejected. It destroys a real order *first*,
and a diner who stops replying halfway — closes WhatsApp, loses signal — is left
with no order and a cart. Worse than a phone call. The restaurant can already
cancel from the console if they agree.

The far commoner case never reaches the order layer at all. **Reconcile Rule E**
corrects it from cart state: `order_modification` → `update` when the dish named
is in the cart and a quantity is stated. Cart membership is the whole
discriminator and it is enough — if the dish is in the cart, that is what they
mean. No order lookup, so `reconcile.py` stays what it is: cart-only, no model,
no taxonomy of its own.

Like Rule B, Rule E can create a mutation where the router produced none, so it
carries the same guards. "Change my order", naming no dish and no number, still
falls through to a refusal.

### Four defects, all found live, none by 595 offline tests

**The console bypassed `OrderService` entirely.** `PATCH /api/orders/{id}`
assigned `order.status` directly. Two consequences: no transition was validated
— which is why the old "Reopen" button appeared to work against a table that has
always refused `completed → new` — and **no `order.status_changed` event was ever
emitted**. The console is the only place status changes happen, so the whole
Event Hubs path existed while nothing travelled it. Found by reading, because
nothing asserted otherwise.

**Cancellation cancelled the wrong order.** The diner's newest order was
`preparing` and an older one was still `new`. Asked to "cancel my order", the
first version scanned for anything cancellable, found the old one, and cancelled
it — refusing nothing, reporting success, for an order the diner was not
thinking about. Nobody means "the oldest thing you still have open." Now the most
recent *live* order decides: if it cannot be cancelled, that is the answer, not a
search for one that can.

**`.env` values were truncated at the first semicolon.** An unquoted `KEY=a;b` is
cut at the `;` when the shell sources it — the rest is read as a separate
command. That reduced the Event Hubs connection string from 151 characters to 55,
dropping `SharedAccessKey`, and silently did the same to
`AZURE_STORAGE_CONNECTION_STRING` (434 chars), so image uploads were broken too.
The relay's `SaslAuthenticationFailed: Value cannot be null` reads as an Azure
outage rather than a mangled secret. **Every value in `backend/.env` is now
single-quoted.**

**`. .env` fails silently in zsh** without the `./`, and the backend still
*starts* — `Settings` reads the file regardless — with a router that cannot reach
a model, because `AZURE_AI_*` are read from `os.environ` directly. The exact
invocation is in the file's header comment.

Two smaller ones, both about wording reaching a diner:

- **The composer was paraphrasing decisions.** A diner with no order was told
  *"I can't cancel your order, contact the restaurant directly"* — the model,
  knowing nothing about the outcome, inventing a plausible refusal. Composition
  is now gated on `outcome.message is None`. Every `no_mutation` path in
  `CartPipeline` leaves it unset, so questions are unaffected. Answers are worth
  generating; decisions are not.
- **The agent dropped those decisions on the floor.** With `composed_by` now
  None, a NO_MUTATION outcome carrying its own wording fell through to the
  recommendation carousel: asking to cancel a non-existent order returned
  "Here's what people order most".

### Configuration is now recoverable

`backend/.env` (gitignored) holds all seven secrets plus a durable `SECRET_KEY`,
so a restart no longer logs every console user out. Before this they existed only
in the running uvicorn process's environment, and two of them (`AZURE_AI_*`) are
not in Key Vault at all — a restart meant reconstructing them by hand.

### Verified

- **619 offline tests** (was 595) + `verify_whatsapp.py` 10/10.
- **213-case cart benchmark: 211/213 = 99.1%**, from 98.1% before this phase.

  | | before | after taste graph | after Rule E |
  |---|---|---|---|
  | overall | 98.1% | 98.6% | **99.1%** |
  | `update` group | 95.5% | 95.5% | **100%** (22/22) |
  | intent accuracy | — | 89.3% | 90.4% |
  | missed mutation | — | 2.8% | 1.9% |
  | **spurious mutation** | 0.0% | 0.0% | **0.0%** |
  | **ambiguous-op safety** | 100% | 100% | **100%** |
  | executor correctness | 100% | 100% | **100%** |

  The taste graph moved nothing outside the ±1.9pp noise floor, which is what
  "the cart path never reads the graph" had to mean in practice. Rule E then
  took the `update` group to 100% by recovering `update-multi-3` — the case it
  was written for — with every safety invariant unchanged.

  **The two remaining failures are both Indic-script dish names**: `रेंडु गुलाब
  जामुन` and `ఒక గులాబ్ జామున్` resolve NOT_FOUND, because `ReferentResolver`
  matches Devanagari and Telugu against Latin menu names. A real gap, distinct
  from anything in this phase, and the honest next target for the resolver.
- **Live, end to end**: place → ask status → cancel unconfirmed (asks) → confirm
  (cancels) → Postgres `cancelled`, events `order.placed` then `order.cancelled`.
- **Live, the full loop**: console advances `new → preparing` →
  `order.status_changed` emitted with `previous=new` → relay publishes → the
  diner asking "is my food ready yet?" is told *"being cooked now"*. Restaurant
  action to diner answer, through a pipeline that had never carried a status
  change before.
- **Reorder**: "give me the usual" rebuilds the cart from the last order,
  itemised with totals and a Place order button.

### Left to do

- **Handset testing** — the cancel and reorder buttons, plus the taste consent
  prompt, `taste:yes` and `FORGET ME` from [§26](#26-cross-restaurant-taste-knowledge-graph-2026-08-18).
  Blocked on a **System User token**: user tokens last ~2h and have cut short
  every live test, and the failure is asymmetric — inbound keeps processing while
  replies stop, which reads as a hang.
- **Rotate the App Secret.** `bfd281a79312cd9df0eabb4c3c56cc92` was pasted into a
  transcript. Signature verification fails closed, so rotation breaks inbound
  until the new value is deployed: reset it, put it in `.env` quoted, restart
  `webhook.py`, and confirm with `verify_whatsapp.py` — which signs its own
  payloads — before any handset traffic.
- **Conversation memory** remains the largest quality ceiling. Every message is
  still classified in isolation; `DinerSession` holds `last_added` /
  `last_referenced` / `last_shown`, not a transcript.

---

## 28. The order engine: admission, acceptance, notifications (2026-08-19)

[§22](#22-orderservice--azure-event-hubs-over-kafka-2026-08-18) made an order
durable. [§27](#27-order-lifecycle-status-cancellation-reorder-2026-081819) made
it operable. It still was not *managed* — and the production data said so:

```
new         n=4   oldest = 22.8h     ← nobody accepted, nobody noticed
preparing   n=1   oldest = 12.1h     ← started cooking, never finished
```

Four orders sat unacknowledged for the best part of a day. **No mechanism in the
system would ever have noticed**, and the diner was told nothing — a grep for
outbound messaging in `backend/app/` returned nothing at all. An order could also
be placed at 3am, because `restaurants.hours` is a human-readable string that no
code read.

### Two decisions did most of the work

**`new` already meant "awaiting acceptance".** No new status was needed: accept
is `new → preparing`, reject is `new → cancelled`, and both were already legal.
What was missing was not a state — it was actions, a timer, and a reason.

**Notifications are driven from Postgres, not Kafka.** Routing them through
`nokvo.orders` would look tidier on a diagram, and is wrong: a customer-facing
message must not stop flowing because a broker is unreachable. That is not
hypothetical — a truncated connection string ([§27](#27)) took publishing down
for hours the same day while orders kept flowing normally. Event Hubs keeps
analytics and external consumers; a `notifications` row written in the **same
transaction** keeps the diner.

```
set_status()
  ├─ orders.status                  ┐
  ├─ outbox_events   (analytics)    ├─ ONE transaction
  └─ notifications   (the diner)    ┘
```

The outbox pattern, applied a third time, for the third time for the same
reason: the message is a *consequence* of the write, never a precondition.

### Admission control

`place_order()` now refuses before anything is written: closed, manually paused,
at capacity, or containing a dish that has since sold out. `restaurants.hours`
stays as the string the composer shows; alongside it sit `opens_at`,
`closes_at`, `timezone`, `accepts_orders`, `max_concurrent_orders`.

All nullable or defaulted, so **no existing restaurant's behaviour changed** —
NULL hours mean always open, which is what every row had.

**Overnight hours are why `is_open_at()` is a function.** A kitchen open
18:00–02:00 is ordinary, and `opens <= now <= closes` says it is *never* open:
23:00 is not between 18:00 and 02:00, and neither is 01:00. When the window wraps
midnight the test inverts to an OR.

Availability is re-read at placement rather than trusted from when the item went
into the cart — a cart can be an hour old, and accepting an order for something
since sold out is a phone call the restaurant has to make.

**Every refusal is a specific, actionable sentence**, carried all the way to the
diner: the backend puts it in `detail`, `nokvo_client.CartAPIError` extracts it,
and `agent.py` relays it verbatim rather than inventing an apology.

```
"Spice Route Kitchen is closed right now. We open at 11am."
"Chicken 65 just went off the menu, so that's not available right now."
"The kitchen is at full capacity right now. Try again in a few minutes."
```

### Acceptance, and a destructive timer built carefully

**Auto-cancel on SLA breach was chosen over escalation.** The risk is real and
worth recording: a merely busy kitchen has genuine orders destroyed by a timer,
and the timeout becomes a business-critical number that will be wrong for
someone. Four guards make it as safe as a timer can be, and each is load-bearing:

1. **Only an order still at `new`.** `accepted_at IS NULL` is in the query, not
   in a later branch — an order the restaurant ever took responsibility for is
   unreachable from the sweeper. It cannot touch food that is cooking.
2. **The timeout is per restaurant** (`acceptance_sla_minutes`, default 20). A
   global constant would impose a service level on kitchens that never agreed
   to one.
3. **A warning always precedes a cancellation.** At half-time the diner is told
   it is running late, and `sla_warned_at` makes that exactly-once — the sweeper
   ticks every 60s, so without it they would be told once a minute.
4. **A per-restaurant advisory lock**, as `OutboxRelay._owns` uses, so two
   replicas cannot both cancel the same order.

Orders stuck in `preparing` are **flagged and never touched**. The kitchen has
committed to real food; only a human can decide what happened to it.

`cancelled_by` (`diner` / `restaurant` / `system`) and `cancellation_reason` are
recorded, because a cancellation that says nothing about who ended it or why
made the 22.8h backlog unanalysable after the fact — and left the diner with
"cancelled" and no explanation. A restaurant rejecting must now pick a reason;
the API returns 422 without one.

### The 24-hour window, from data that already existed

Meta permits free-form messages only within 24h of the diner's last inbound
message. **`processed_messages.received_at` already records every inbound
delivery for idempotency**, so `MAX(received_at)` per diner *is* the window — no
new tracking, no new table.

Outside it a notification is marked `skipped_window` and **never attempted**:
visible and countable, with no failed send and no policy exposure. Templates are
a later addition once App Review clears; nothing here needs them.

`notifications.event_key` is UNIQUE (`"ND072622:order_preparing"`) and that is
the entire idempotency story — WhatsApp has no idempotency key on send, so a
retried dispatch would message someone twice with no undo. The same mechanism
`processed_messages.provider_message_id` uses inbound, now applied outbound.

Wording is templated, never model-generated. §24 settled that: answers are worth
generating, receipts are not.

### Verified

- **657 offline tests** (was 619) + `verify_whatsapp.py` 10/10.
- **The sweeper met the exact backlog it was built for.** On first start it
  auto-cancelled all four stale orders, emitted four `order.cancelled` events,
  and queued four explanations.
- **The window logic fired correctly on real data, uncontrived.** Those four
  diners had last written over 24h earlier, so all four notifications were
  `skipped_window` and **no send was attempted**. A diner who had written five
  minutes earlier took the other branch and was attempted — failing only on the
  unset `WHATSAPP_TOKEN`, which is the documented degradation: notifications
  queue in Postgres until a token exists.
- **Admission live**, all four refusals, each with its own sentence, and the
  closed-kitchen message reaching the diner through `agent.handle()`.
- **213-case cart benchmark**: 210/213 this run against 211/213 on the previous
  one. Both inside the ±1.9pp noise floor, and the difference is a *different*
  case failing each time — `update-multi-3` (Rule E's target) is fixed and
  stayed fixed, while `update-single-1` flipped to `complex_multi_constraint_search`
  this run. Intent accuracy rose (90.4% → 91.4%). Spurious mutation **0.0%**,
  ambiguous-op safety **100%**, executor **100%**, non-mutating **100%**.

### Left to do

- **`WHATSAPP_TOKEN` is unset**, so notifications queue rather than send. The
  System User token from [§27](#27)'s blockers unblocks this and the handset
  testing at once.
- **Console UI for accept/reject** with the reason picker, and a settings surface
  for hours, capacity and SLA. The API is done; the board still only advances.
- The two Indic-script resolver failures remain the honest next target.

---

## 29. Discovery search: the first public endpoint (2026-08-20)

`GET /api/discovery/search?q=&lat=&lng=&limit=` — restaurants and dishes
matching a substring, for the type-ahead behind the discovery chat box. Built
in `backend/app/api/discovery.py`, registered in `main.py`, covered by
`tests/discovery/` (11 tests; suite is 668 passed / 21 skipped).

### It is public, and that was forced rather than chosen

Both existing auth patterns fail for a type-ahead, and understanding *why*
matters more than the conclusion, because the same reasoning applies to every
diner-facing surface added from here.

| Pattern | Used by | Why it fails here |
|---|---|---|
| Session cookie | `/api/chat`, the console | The diner in the search box has not signed in. Behind a session the box returns nothing to precisely the person it exists for. |
| Shared secret | `/api/diner/*` (`DINER_API_KEY`) | Works because `agent.py` is a server and a server can hold a secret. This runs as JavaScript on a phone; any key ships to the browser and is a speed bump. |

So the endpoint is public, and the payload is picked to make that *safe*
rather than merely tolerable: name, cuisine, area, dish names, prices — what a
restaurant already publishes to be found by. No diner data, no orders, no cart.
`test_payload_carries_no_private_data` asserts the exact field set rather than
assuming it, so a field added to `Restaurant` or `MenuItem` later cannot become
world-readable by being added to a response schema without a test failing.

What public actually costs is scraping and hammering, and **authentication
would not have answered either** — a key in the browser is read out and reused.
The brakes are structural instead: `MIN_QUERY = 2`, `SCAN_CAP = 60` rows before
ranking, `limit ≤ 20`. Rate limiting belongs at the ingress and is not built.

### Four decisions inside the query

1. **LIKE wildcards in the query are escaped.** `%` and `_` are wildcards, so
   an unescaped `%` from a diner typing "50% off" widens their own query into a
   scan matching everything — a broken search, and on a public endpoint a free
   table dump. `_contains()` escapes all three characters and every call site
   passes `escape="\\"`.

2. **Distance is computed only when both points are known.** `Restaurant.latitude`
   is nullable and the model already says why: a restaurant without coordinates
   is ranked by other signals and never described as near or far. Unknown
   distance sorts *last*, never as zero — "we don't know" must not outrank
   "2 km away".

3. **Demo listings are flagged, not filtered.** All twelve seeded restaurants
   are `is_demo`, so excluding them returns an empty search. `is_demo` rides in
   the payload and the caller MUST mark it — a demo listing shown as a real
   business is a restaurant that cannot fill the order.

4. **Tag matching casts JSON to text.** `MenuItem.tags` is JSONB on Postgres
   and JSON on the SQLite the offline suite runs against, with no containment
   operator common to both. Casting to text and matching the serialised array
   is portable and good enough to *suggest*; it is substring, not containment,
   so "veg" also matches "non-veg". Worth a real index if tag search ever
   carries weight beyond the type-ahead.

### Verified live

Against `nokvo-dine-pg-test` with the seeded fixtures: `dum` → Deccan Dum House
at 5.2 km from Banjara Hills; `south` → Amma's Tiffin Room at 0.0 km from its
own coordinates; `tangy` → three dishes by tag; `%%` → nothing; `b` → nothing.

### The type-ahead (frontend)

`lib/dine/search.ts` + `components/dine/SearchResults.tsx`, wired into the
composer. **One input, two behaviours**: a diner who knows what they want types
the dish and is taken to the kitchen; a diner who does not describes a craving
and presses Enter. Nothing asks them to pick a mode.

- **Picking a result hands off to that restaurant's own WhatsApp** — the reason
  `whatsapp_phone` exists. `wa.me` opens the chat with the text pre-filled and
  the diner presses send themselves; nothing is sent from a keypress in a
  search box. `DishHit` carries `restaurant_whatsapp_phone` for this, added
  after the fact: a diner searching "biryani" picks a *dish*, so without it the
  commonest row in the list could not finish the journey.
- **Enter still sends the typed message** whenever no row is highlighted, and ↑
  from the first row returns to the text. The chat is never captured by the
  search.
- **Arrow keys are not intercepted while an IME is composing.** Telugu and
  Hindi input use arrows for candidates and Enter to commit — first-class on
  this surface, not an edge case.
- **Requests are aborted, not just debounced.** Typing "biryani" otherwise
  leaves seven requests racing and the list settles on whichever landed last.
- **No entrance animation on the panel**, unlike everything else here. It
  reopens on nearly every keystroke, so a 420ms fade means it spends its life
  fading rather than being read — and the compositor layer a running animation
  forces made it visibly blend with the thread behind it.
- **Nothing searched while an answer streams**, and every search failure is
  swallowed to "no suggestions": search is an enhancement, and an error card
  under the composer would make a working surface look broken.

### Two ceilings, added after it hung (2026-08-20)

With the machine's DNS down, search did not fail — it **hung**, past 25s, with
no error anywhere to say why. `pool_pre_ping` opened a fresh connection, waited
on a socket that would never answer, and the request behind it waited with it.
The type-ahead simply stopped responding.

- **`app/core/db.py`** now passes asyncpg `timeout=5.0` and
  `command_timeout=15.0`. Postgres only — aiosqlite takes a `timeout` too but
  means "how long to wait on a file lock" by it, so passing it there would be a
  silent mistranslation. Every caller of the database inherits this, not just
  search.
- **`QUERY_BUDGET_SECONDS = 3.0`** on the handler. A type-ahead slower than
  that has already missed its moment — the diner has typed two more characters
  and a newer request is on its way.

A timeout or a `SQLAlchemyError` returns **empty results, not an error**, and
the cost of that is worth stating: "the database is unreachable" then renders
identically to "nothing matched". It is tolerable here because the surface
degrades to *no suggestions* rather than to *no restaurants exist*, and a diner
reads an empty dropdown as "keep typing". It would not be tolerable on anything
they act on. Failures log at WARNING.

Measured with DNS down: **hung past 25s → 3.078s, empty, HTTP 200.**

### Spelling: `biriyani` found nothing (2026-08-20)

Reported as "search is not working". It was, for one spelling:

| query | dishes |
|---|---|
| `biryani` | 3 |
| `biriyani` | **0** |
| `briyani` | **0** |

One letter. [§25](#25) already records that for Indic-language diners this
variance is the norm rather than an edge case — and the cart resolver already
solved it, with a threshold **measured against this menu**: real transliteration
variants bottom out at 0.727, the closest genuinely different pair
(biryani/phirni) tops out at 0.615, and 0.70 sits in the gap.

So the rule moved to `app/core/similarity.py` and both callers now share it. A
measured constant in two places is two places to drift, and the resolver's test
that re-derives the gap from `menu.json` must guard every user of the number,
not only the one it was written for. The resolver keeps its private aliases, so
nothing else in that file changed.

In discovery it runs **only as a fallback**, when exact substring found
nothing: substring is faster, more precise, and right nearly always. The
completeness rule comes with it — every word the diner typed must find a
near-match — because matching on any word overlap is exactly how "mutton
biriyani" becomes Chicken Biryani.

| query | result |
|---|---|
| `biriyani`, `briyani`, `birayani` | all three biryanis |
| `mutton biriyani` | Mutton Dum Biryani **only** |
| `prawn biryani` | nothing — not on this menu |
| `phirni` | Phirni only; the 0.615 pair stays separate |

### The fix was wrong, and live data said so

First live query after enabling it: `biriyani` returned **Osmania Bake House**,
whose cuisine is "Irani".

```
biryani / irani    0.833   different words
jamoon  / jamun    0.727   same word, respelt
```

**No threshold sits between those.** Raising `SIMILAR_ENOUGH` to exclude
"irani" destroys "jamun". The 0.70 constant was measured against *dish words*,
where `irani` was never a competitor; widening the pool to restaurant cuisines
broke the property it relied on — a measured number stays true only over the
data it was measured on.

`SequenceMatcher` is generous when a short word is nearly a subsequence of a
longer one, which is exactly that failure. Length is the discriminator ratio
lacks: a transliteration variant respells a word without changing how long it
is. Every true pair differs by at most **one** character — biriyani/biryani,
jamoon/jamun, decan/deccan, tanduri/tandoori, hyderbadi/hyderabadi — while
irani/biryani differs by two and irani/biriyani by three.

So `similar()` takes an optional `max_length_gap`, discovery passes `1`, and
the cart resolver passes nothing — its behaviour is byte-for-byte unchanged,
because it was measured on a pool where no such pair exists.

Verified live: `biriyani` → five biryanis and **no** restaurants; `biryani` →
the same five; `decan` → Deccan Dum House.

`FUZZY_SCAN = 400` bounds the fallback. **`pg_trgm` with a GIN index is the
real answer** and is what this should become; it is Postgres-only and the
offline suite runs on SQLite, which is why scoring a bounded scan in Python is
what works on both today. Trivial at twelve restaurants; not a plan for twelve
thousand.

### Left to do

- **Repeated failures still pay the full budget.** Every keystroke waits 3s
  while the database is down, exactly as every message waits 8s while the
  classifier is ([§32](#32)). One circuit breaker would fix both: after N
  consecutive failures, skip the call for a while.
- **Geolocation is not requested**, so `distance_km` is null in the browser
  even though the endpoint computes it. A "show distances" affordance that asks
  on click — rather than a prompt on first keystroke — is the honest version.

---

## 30. The discovery UI: rebuild, and the real logo (2026-08-19/20)

`/dine` was a working chat in a mobile column stranded on a desktop screen.
This is the pass that made it a product. Files: `app/dine/{page,layout}.tsx`,
`components/dine/*`, `components/Logo.tsx`, the `--dine-*` half of
`app/globals.css`.

### Six defects, all found by looking at it rather than by reasoning about it

1. **The page scrolled instead of the thread.** `min-h-dvh` is a floor, so the
   panel's `flex-1` had nothing definite to resolve against: it grew to its own
   `max-h`, the root grew with it, and the composer went below the fold on any
   long answer. `h-dvh` fixed it — every `flex-1` and `min-h-0` beneath it now
   divides up something real.
2. **Markdown rendered as literal text.** The models emit headings, lists and
   emphasis; only `**bold**` was handled, so `*emphasis*` showed its asterisks
   and lists showed their hyphens. `RichText` now parses the rest — still
   hand-built React nodes, no dependency, no `dangerouslySetInnerHTML`.
3. **Autoscroll fought the reader.** `scrollIntoView` on every render dragged
   the thread back to the bottom while the diner was scrolled up reading it.
   It now follows only when already pinned, with a "Latest" pill to return.
4. **Two thinking indicators** could render at once, because "is it thinking?"
   was asked in two places. It is now one question about content, asked once.
5. **No way to stop a running answer.** The send button becomes stop.
6. **A single-line `<input>`**, replaced with an auto-growing textarea with an
   IME composition guard — this surface answers in the diner's own script by
   design, so Enter committing a half-typed Telugu word is a real case.

`3455.46 ms` and a raw `45%` were also shown as chips, giving debug output the
weight of content. They are now one quiet line: `2.9s` and a three-bar meter,
with the exact figure in a `title` for whoever is debugging the router.

### The logo

The supplied master is 1080×540 with the artwork occupying **869×119** of it —
78% transparent padding, so the file rendered unmodified at any useful height
is a fifth the size you asked for. Cut to its alpha bounds with a pure-`zlib`
PNG decode (no Pillow in this environment) into `public/brand/`: the lockup,
and the mark alone at 165×102.

**It is drawn in silver on transparent — artwork for a dark background.** On
the console's white header the near-white wordmark is simply invisible.
`.nokvo-art` inverts it under `prefers-color-scheme: light`, in CSS rather than
through a prop, so no caller can place the logo somewhere it disappears.
`invert(1)` maps the silver ramp onto #1f1f1f–#5f5f5f, so it lands as a dark
grey gradient and the metallic character survives.

It replaces the placeholder flame in four places: the dine header, the empty
state, the console `NavBar`, and `AuthForm`. The eight remaining "NOKVO Dine"
strings are `<title>` metadata and one `aria-label` — a browser tab and a
screen reader cannot take an image.

Sized by HEIGHT everywhere, never dropped in a square slot: the mark is 1.6:1
and the lockup 7.3:1.

### Left to do

- **Light mode and 390px are still unverified.** Both are written; only dark at
  desktop width has actually been looked at.

---

## 31. `/dine` is open to anyone (2026-08-20)

`POST /api/chat` no longer requires a console session. `/dine` is the central
discovery surface — the thing a stranger opens before they have chosen a
restaurant, let alone made an account — and a login in front of it meant a
diner's very first message failed on the one surface built for people who have
never been here.

The session dependency was the **only** thing the endpoint used auth for: the
handler declared `user: CurrentUser` and never read it. Nothing but `/dine`
calls it, so removing it changed no other caller.

### What replaced the login, and what did not

Nothing replaced it as a *gate*, deliberately. But `/api/chat` spends money on
every call — [§2](#2)'s third trap records the classifier prompt alone at
~6,760 tokens, "most of the bill" — and an open endpoint that bills per request
needs a floor:

- **`app/core/ratelimit.py`** — a per-IP sliding window. 20 messages/min on
  chat, 60/min on discovery search. Both are far above any real diner and far
  below an unattended loop. Verified: the 61st search in a minute returns 429
  with a sentence, not a status code.
- **A global ceiling**, 600 chat requests/hour across *everyone*. The per-IP
  window assumes an abuser has one address, which is wrong for a proxy pool, a
  botnet, or ordinary mobile data — so on its own it stops carelessness and
  nothing else. The ceiling assumes nothing and is the only control here that
  bounds the bill however the traffic is spread. It can also refuse honest
  diners, so it is set from a budget, and tripping it logs at WARNING because
  the alternative is finding out from an invoice.
- **The key table is bounded** (8,192 clients, least-recently-seen evicted).
  An unbounded one turns the limiter into the leak it was added to prevent.
- **A total-length cap on the conversation.** 40 messages × 4,000 characters is
  ~40k tokens billed per request, which was survivable behind a login and is
  not now. Capped at 20,000 characters total; a real conversation is nowhere
  near it, a pasted novel is. Returns 422.

### ⚠️ `TRUST_PROXY_HEADERS` must be turned on when this deploys

It defaults to **False**, and that default is correct locally and wrong in
production, in a way that looks like a working system in both directions.

- **Off, behind Container Apps' ingress**: `request.client.host` is the
  *ingress's* address for every diner, so the entire world shares one 20/min
  bucket. Chat stops working for everybody after twenty messages. Loud, at
  least.
- **On, exposed directly**: `X-Forwarded-For` is attacker-controlled, so a
  fresh value per request means a fresh bucket per request and the per-client
  limit does nothing at all — while still logging, still returning 200s, and
  still looking exactly like a limiter.

Only turn it on where something in front **overwrites** the header rather than
appending to what the client sent. Container Apps' ingress does. The default is
off because the failure it produces is visible.

**The limiters are in-process and in-memory**, so each replica counts
separately — with N replicas the real ceiling is N × the configured one — and a
restart forgets everything. They are a brake on casual abuse and on a runaway
client, not a defence against a distributed one. Real rate limiting belongs at
the ingress, where it sees every replica at once and rejects before a worker is
occupied.

### Checked and found not to be a problem

**Off-topic traffic does not escalate to an expensive model.** `unknown` is a
`complex` intent, and `complex` was the tier to worry about — but `routing.json`
maps it to `nano`, so somebody using the food bot as a free general-purpose LLM
gets the cheap deployment, not the dear one. Worth stating because the taxonomy
docstring says `unknown` "routes to the most capable model", which reads as the
opposite until you follow it into the tier map.

### Still open

- **Nothing refuses off-topic questions.** The rate limit bounds how *much*
  someone can misuse this; it does not stop the bot answering homework at
  NOKVO's expense. A cheap scope check before dispatch is the next control.
- **Abuse is visible only in logs.** No metric, no alert. A tripped ceiling
  says so at WARNING and that is all.

It is applied as a **dependency**, not a call inside the handler. `search()` is
called directly by `tests/discovery/` precisely because its inputs are its
inputs; threading a `Request` through for a cross-cutting concern made twelve
tests fail on constructing a fake HTTP request to exercise a database query.
The failure was the design review.

### The frontend lost a branch

`DineErrorKind` no longer has `unauthenticated`, and the error card no longer
offers "Sign in". On a surface open to everyone there is no account a diner
could go and get that would fix anything, so the only honest action is retry.
FastAPI's `detail` is lifted out of the response body, so the 429 reads as the
sentence the backend wrote.

`credentials: "include"` stays on the transport. The cookie is ignored now, and
keeping it means not revisiting this the day an authenticated chat surface
appears.

---

## 32. Reply buttons on the general chatbot (2026-08-20)

`/dine` answered in prose only, so every clarifying question — and the live
streams show it asks one on most turns — made the diner type the answer back.
Now the possible answers appear as tappable buttons, as they already do on
WhatsApp.

This is **not a new vocabulary**. `agent.py` has emitted
`{"kind": "buttons", "buttons": [{"id", "title"}]}` since it was written, and
`agent.py:848` states the principle: *"the composed text leads, and the
affordance follows."* This teaches the web surface to speak it.

Scope: `/dine` only. `agent.py`, `whatsapp_api.py` and `app/chat/composer.py`
are untouched, so nothing on the live ordering path changed.

### The model emits them in-band

```
Which biryani did you have in mind?
[[OPTIONS]] Chicken | Mutton | Veg
```

~30 output tokens per turn, no second call, no added latency — which matters
because [§2](#2)'s third trap is that token cost here is the bill. A second
extraction call would have doubled the prompts.

**Pipe-delimited, not JSON.** The trailer arrives mid-stream in fragments. A
truncated JSON object is unparseable garbage; a truncated pipe line just yields
fewer options.

### `app/chat/options.py` — the part that must not fail

The only visible way this breaks is literal `[[OPTIONS]]` on a diner's screen,
so `OptionsFilter` holds back the last `len(SENTINEL) - 1` characters of every
delta. A sentinel split across chunks — `"[[OP"` then `"TIONS]] a | b"` — is
therefore always reassembled before any of it could have been emitted, because
that is the longest possible partial match. `tests/chat/test_options.py`
parametrises **every** split point rather than sampling; the off-by-one only
shows at one of them.

Trailing whitespace is held back too. The model writes a newline *before* the
sentinel, and emitted eagerly that newline is already gone by the time the
sentinel is recognised — leaving the answer ending in a stray blank line that
no later `rstrip` can reach.

**Every failure path is fail-open**: no sentinel, an empty trailer, an
unparseable one, or a model that ignores the instruction entirely all yield
zero options and unmodified prose. Observed live: one reply asked a question
and emitted no trailer, and simply rendered as it would have before.

**The caps are WhatsApp's** — 3 buttons × 20 chars, or 10 list rows × 24 —
duplicated from `whatsapp_api.py` rather than imported, because `agent.py` is
stdlib-only by decision ([§3](#3)) and cannot import this package. Keeping the
numbers in step makes a payload built here renderable on WhatsApp unchanged, so
reusing it there later is wiring rather than redesign. ≤3 render as buttons and
more as a list, the same choice `agent.py` makes between `send_buttons` and
`send_list`.

### These are suggested replies, not resolved actions

`app/api/diner.py:641` records that *"a tapped button is not natural
language"*: WhatsApp buttons carry ids (`act:cart`, `confirm:yes`) that resolve
to an action, skipping the router and the referent resolver.

The general bot has no action layer, so a tapped option sends its text as the
diner's own message through the ordinary path. It saves typing; it resolves
nothing. Nothing downstream should be written as though it does.

Options render **only on the newest message**. Buttons from three turns back
still look tappable and answer a question the conversation has moved past.

### A stall this uncovered, unrelated to buttons

`_stream()` emitted `start` **after** `await engine.route(...)`. Routing takes
~2.5–3.5s normally, and was measured at **62.6s** during this work while Azure
was slow. For that whole time the client held an open 200 response with zero
bytes in it — indistinguishable from a dead backend — and the UI sat on
"Thinking" with nothing to say. `start` now goes out first, so the connection
announces itself before anything is known about the answer.

**Then the machine's internet went down entirely**, which turned the same
weakness into a total outage of the surface, and made the real shape of it
obvious. The tiers already degraded correctly — `_safe()` swallows a broken
tier, `failure_decision()` covers all of them failing — but **nothing bounded
how long they were allowed to take to fail**. Two ceilings now do:

- **`ROUTE_BUDGET_SECONDS = 8.0`** in `app/router/service.py` wraps the whole
  classification step. Above a healthy call (~2.5–3.5s p50, measured), below
  the point where a diner concludes it is broken. Exceeding it is not an error:
  routing falls back to `failure_decision`, the same outcome as every tier
  failing, reached sooner. Every caller benefits, including the composer.
- **`CONNECT_TIMEOUT = 5.0`** in `app/chat/dispatcher.py`. `REQUEST_TIMEOUT`
  stays 60s because a long answer legitimately streams for a while, but
  *reaching* Azure either works in a moment or is not going to. `httpx.Timeout`
  separates the two; one number for both meant an unreachable endpoint burned
  the full 60s before raising.

Measured with DNS down: **60s+ of silence → a real answer in 9.3s**, routing
falling back at 8006ms with `source: "failure"` and the floor model answering.

**Still open:** while the classifier stays down, *every* message pays the full
8s budget. A circuit breaker — skip the LLM tier for a while after N
consecutive failures — would make the second and later messages instant. Live
evidence it is worth having: a four-turn conversation in this state cost 8s per
turn, every turn. Also note the floor model writes **worse options**: one reply
asked for a delivery address and offered "Dine-in | Takeaway | Delivery",
answering the previous question rather than its own.

### Verified

- 21 filter tests, every sentinel split point among them. Suite: 698 passed,
  21 skipped.
- Live wire: `I want biryani tonight` → visible text ends clean, `data-options`
  carries `["Chicken biryani", "Mutton biryani", "Veg biryani"]`, style
  `buttons`, **zero** leaked deltas.
- Browser: buttons render under the answer, tapping one posts it as the diner's
  bubble, and the previous turn's buttons clear.

---

## 33. The delivery address, as fields (2026-08-20)

"Please share your delivery address" produces whatever the diner happens to
type, and what they happen to type is missing the flat number about as often as
not — which is the commonest reason a rider ends up phoning. `/dine` now asks
for the parts separately: flat or house number, block or apartment, street,
landmark, city, pincode, phone.

Same mechanism as [§32](#32)'s buttons. The model ends its reply with
`[[ADDRESS]]`, the backend strips it and emits `data-address-request`, the
client renders the form.

### One filter, not two

`[[ADDRESS]]` was added to the SAME `OptionsFilter` rather than given its own.
A second filter chained after the first would double the surface on which `[[`
can escape onto a diner's screen, and that is the only way this family of
features fails visibly. `SENTINELS` is now a mapping, the hold-back is sized to
the longest of them, and the earliest one in the stream wins — so a model that
emits both keeps the one it committed to first. Every split point of the new
sentinel is parametrised in the tests, as it was for the old one.

The address request deliberately carries **no payload**. The field list is the
client's business; a model choosing the fields is a model inventing a form.

### It creates no new data path

This is the part worth being precise about, because a form that collects a home
address and a phone number invites the assumption that something now stores
them.

`POST /api/chat` is **stateless** — the client sends the whole conversation
each turn and nothing is persisted server-side — so the form's output is
submitted as an ordinary message. It is exactly what a diner typing their
address by hand already produces, only complete and validated. No table, no
retention policy, no consent surface, because no new place for the data to live
was created.

What is true here is equally true of a typed address, and is unchanged by this:
it travels to the model as prompt content. Anyone wiring this to storage later
should start at `Diner` and the consent versioning in `app/taste/consent.py`
([§26](#26)), not by adding a column.

### Validation is Indian, not generic

- Pincode `^[1-9][0-9]{5}$` — six digits, never leading zero.
- Phone `^(?:91)?[6-9][0-9]{9}$` — ten digits starting 6–9, `91` prefix optional.
- Fields carry real `autoComplete` tokens (`address-line1`, `postal-code`,
  `tel`) so the browser's own address autofill works, and 16px inputs for the
  same reason the composer has them: anything smaller and iOS zooms the page.

Submitted, the fields compose into the lines a rider would actually read:

```
302, Blue Ridge Apartments
Road No 12, Banjara Hills
Near Karachi Bakery
Hyderabad 500034
Phone: 9876543210
```

### ⚠️ The question that prompted this should not have been asked

The reply that started this — *"Please share your delivery address and a
reachable phone number"* — came from the **floor model improvising an ordering
flow that does not exist on this surface**. `/dine` is public discovery; it
takes no orders and hands off to the restaurant's own WhatsApp
([§29](#29), [§31](#31)). It only said that because routing had failed to
`nano` while the network was down.

The form is built and works. But the better fix for that specific reply is
upstream: either `/dine` grows a real order path, or its prompt stops it
roleplaying one. Until one of those happens, the form can be rendered on a
surface that cannot fulfil what it is collecting for — and **WhatsApp Flows is
where an address belongs**, on the surface where `agent.py` actually places the
order.

---

## 34. `/dine` answers with kitchens, not just prose (2026-08-21)

A diner asks in natural language and the reply is now two or three sentences of
prose followed by **real restaurant cards** — each carrying the dishes that
matched, prices, veg marks, opening state, and a WhatsApp handoff. Discovery,
not ordering ([§29](#29), [§31](#31)).

This closes the open item [§33](#33) ended on, and it closes it the way that
section said it should be closed: upstream, in the prompt and the retrieval,
rather than downstream in a nicer form.

### The problem was that the bot could not see

`POST /api/chat` had **no database access and no tools**. It answered in prose
about kitchens it could not see, name or reach, and the only real restaurant
data on the surface was trapped in the type-ahead dropdown above the composer.
Its system prompt opened *"You are the NOKVO Dine assistant for a restaurant on
WhatsApp"* — a per-restaurant ordering bot, which is a different product.

**The cards are the retrieval result and the prose is written from it.** The
model is never the source of a restaurant name. That is [§26](#26)'s "the model
phrases, the database decides", applied to the discovery surface.

### Retrieval is mechanical, and concurrent with routing

```
diner message
   ├─ parse()          pure, microseconds
   ├─ engine.route()   ~2.5–3.5s   ─┐ asyncio.gather
   └─ find_places()    ~50ms       ─┘
                ↓
   data-routing → data-places → text-start → deltas → text-end → data-options
                     ↑ cards on screen before the first token
```

**No second model call.** [§2](#2)'s third trap records the classifier prompt as
most of the bill and [§32](#32) rejected an extraction call for buttons on that
exact ground; the same reasoning applies here, and `app/discovery/query.py` runs
in microseconds and is exhaustively testable, which the model version would not
be. Running it inside the same `gather` as routing makes it free in wall-clock
terms.

`data-places` is **omitted entirely** when nothing is found, exactly as
`data-options` is when the model asked nothing. An absent part means "nothing
matched"; an empty list would have the client render a "0 kitchens" header.

### Why the parser has filters and not just keywords

Three of the four opening prompts the empty state puts in front of a diner
carry **no searchable noun at all**:

| opener | terms | filters |
|---|---|---|
| Best biryani near me | `biryani` | — |
| Something spicy, under ₹400 | — | `spice=hot`, `≤ ₹400` |
| Vegetarian dinner for two | — | `veg` |
| A light dinner, nothing heavy | `light`, `heavy` | — |

A keyword-only parser returns nothing for the buttons the page itself offers.
Two rules inside it are correctness rather than coverage, and both are
parametrised in `tests/discovery/test_query.py`:

- **Negation is matched and consumed first.** "not spicy" contains "spicy", so
  a parser that checks for heat first reads it backwards and serves a chilli
  dish to the diner who asked to avoid one.
- **A bare number is not a ceiling.** "Biryani for 400" could as easily be four
  hundred people, and a filter invented from an ambiguous number hides results
  the diner asked for, silently.

### Every term must match — the decision the search rests on

`or_` across terms answers "prawn biryani" with every biryani in the city, and
looks like a working search while doing it. It is the same failure [§29](#29)
records as the reason the cart resolver's completeness rule was borrowed, and
`test_search.py` already pins it for `/search`.

A term may be satisfied by the **dish or by its kitchen**, which is the other
half of the rule: "hyderabadi biryani" is one craving spanning two tables — no
dish is called "hyderabadi", no restaurant is called "biryani".

| query | result |
|---|---|
| `mutton biriyani` | Mutton Dum Biryani only, via the fuzzy fallback |
| `hyderabadi biryani` | Deccan Dum House's biryanis |
| `prawn biryani` | nothing, and therefore no cards at all |
| `%%`, `%biryani%` | nothing — wildcards stay escaped |

`matched_on` is checked against the **fuzzy** rule as well as substring.
Reported as a name match, "mutton biriyani" would rank Mutton Dum Biryani below
any kitchen holding the word exactly — the diner's own spelling would demote
the dish they asked for.

### Two defects that only appeared once it was on screen

1. **`SCAN_CAP = 60` silently edited the truth.** "Vegetarian dinner for two"
   matches roughly half the database, and the cap is right for a type-ahead
   with a substring but arbitrary for a craving without one. Live, Deccan Dum
   House came back with two of its three vegetarian dishes and **no expand
   control** — `dish_count` had been truncated along with the rows, so the card
   believed it was showing everything and offered no route to the third.
   `PLACE_SCAN = 240` now bounds this query separately. Still a bounded scan,
   still not a plan for twelve thousand restaurants.

2. **The expand control lied about what it did.** It read "1 more from this
   kitchen" — `dish_count` counts what MATCHED — and then fetched all eight
   dishes on the menu. It now reads "See the full menu": the count is a fact
   about the search, and a label has to be a fact about the button.

### ⚠️ The model invented its own sentinel, and it reached a diner

Asked "Something spicy, under ₹400", `gpt-5-4-nano` ended its reply with:

```
[[Biryani]] Biryani | [[Kebab/Meal]] Kebab/Meal | [[Anything Spicy]] Anything spicy
```

Right idea, wrong sentinel. `OptionsFilter` matched two exact strings, found
nothing to strip, and printed the whole line — which [§32](#32) names as *the
only visible way this family of features breaks*.

**Instructing the model harder does not fix this.** A model that can invent
`[[Biryani]]` can invent anything, so the guard has to hold whatever it
invents. `app/chat/options.py` now recognises any complete `[[…]]` marker that
**begins a line**, treats it as an options trailer, and strips the markers
before splitting on the pipes — so the buttons the model meant are recovered
rather than merely dropped. Two constraints keep it from over-reaching:

- **Line-leading only**, so `[[` inside prose stays ordinary text.
- **Bounded lookahead** (64 chars), so a `[[` that never closes releases
  instead of holding the rest of the answer hostage.

An invented marker is read as **options, never as an address** — erring towards
buttons costs nothing, while erring the other way puts a form collecting a home
address on a surface that takes no orders. Every split point is parametrised,
as it was for the original sentinel.

### The address form is now unreachable from `/dine`, by design

[§33](#33) built it and then said the real fix was upstream. The `[[ADDRESS]]`
instruction is gone from this prompt, and if a model asks anyway the sentinel is
stripped and **no form is rendered** — logged at WARNING, because a model
drifting back into an ordering flow is worth knowing about.

`app/chat/options.py`'s `SENTINELS` mapping, its split-point tests and
`AddressForm.tsx` are all untouched. They are correct, and WhatsApp Flows is
still where an address belongs.

### The public payload got wider, so the guard got wider with it

`Place` and `PlaceDish` add `locality`, `hours`, `opens_at`, `open_now`,
`accepts_orders`, `prep_time_minutes`, `popular`, `image_url`, `tags`.
`test_the_place_payload_carries_no_private_data` asserts the **exact** field
set, as [§29](#29)'s equivalent does, and a second test names what is
deliberately absent: `delivery_fee_paise`, `min_order_paise`, `tax_rate`,
`acceptance_sla_minutes`, ingredients and macros. `/dine` does not price an
order, so it does not publish the inputs to one.

`open_now` is **nullable, not false**, when a kitchen has never configured
hours — every restaurant row predating [§29](#29)'s discovery fields has NULLs,
and none of them should render as shut. `is_open_at()` in
`app/orders/admission.py` is reused rather than reimplemented; it already
handles the overnight case (Charminar Charcoal is 17:00–01:00), and `local_now`
was made public for the same reason.

### Coordinates, and what is not done with them

`ChatRequest` takes optional `lat`/`lng`, and the card group offers "Show
distances" — **on tap, never on load**. A refusal hides the affordance rather
than showing an error; the cards are already useful without it. This closes
[§29](#29)'s "geolocation is not requested" item.

`/api/chat` is **stateless** — the client sends the whole conversation each turn
and nothing is persisted — so a coordinate travels with one request, resolves
one set of distances, and is gone. That is the same argument [§33](#33) makes
about the address form, and it is worth restating because a field carrying
someone's location invites the assumption that something now keeps it.

`data-places` carries the resolved `query` and `filters` so the client can
re-run **the search the server actually ran**, rather than guessing at it and
getting a different set of kitchens back.

### The card, and why it has no photograph

There is no restaurant image anywhere in the schema — not a column, not a
fixture — so a card cannot lead with one and must not leave a grey box where
one would go. It leads with the initial on the saffron ramp, with the gradient
**angle** varying per slug and the hue never varying: four kitchens should be
four distinguishable objects, but four hues would imply a category that does
not exist. `MenuItem.image_url` is carried and rendered as a small thumbnail
when a kitchen has uploaded one, over a tinted ground so a slow blob is a
loading tile rather than a hole.

Restaurant names are set in **Instrument Serif** — the second use of
`.dine-display` in the whole app, and the cheapest thing that makes this read as
designed. It must be the class, never the `font-dine-display` utility; the
comment at `globals.css:249` records why that token resolves to nothing.

Other decisions worth not rediscovering:

- **Cards render DURING streaming**, unlike reply options, which are correctly
  held until the answer finishes. A tapped option sends a message and must not
  answer a half-formed question; a card resolves nothing, and reading it early
  is the entire benefit of emitting it before the first token.
- **⚠️ `page.tsx`'s empty-message guard had to change.** It returned `null` for
  an assistant message with no text — which, now that cards arrive first, is a
  message already carrying four kitchens. Miss this and they never appear.
- **A null `whatsapp_phone` is never a dead control.** The primary action
  becomes "Ask about this kitchen" and posts a chat message, the same fallback
  `Composer.tsx` already used. `Spice Route Kitchen`, seeded from `menu.json`
  rather than the discovery fixtures, has no number and is the live case.
- **`VegMark` and `DemoBadge` moved to `components/dine/Marks.tsx`** and are
  shared with the type-ahead. The veg mark must look identical everywhere it
  appears, and the demo badge is a promise the backend relies on the client to
  keep.
- **The dish name wins the line at 390px.** "Popular" competed with the name
  and the price for one row and the name lost — "Chicken Bir…" tells a diner
  nothing — so below `sm` the signal survives as a dot.
- **`prep_time_minutes` is labelled "~40 min prep", never a bare "~40 min".**
  It is how long the KITCHEN takes, and an unlabelled figure on a restaurant
  card is read as a delivery estimate by anyone who has used a food app — a
  number this surface does not have and could not honestly produce.
- **No new dependency.** Six more hand-drawn glyphs; the frontend still has
  five runtime packages.

### The card has to say WHY, not just what

The first version showed the right kitchens with the right dishes under them
and never said that the dishes were the **reason** for the kitchen. A diner
reading a restaurant with three dishes below it is left to infer the connection
back to what they typed, and inference is not something a card should ask for.

Each card now carries one line above the dish rows — a `WHY` label, then the
reason — and the rows below it are the evidence:

| the diner asked | `matched_on` | the line reads |
|---|---|---|
| best biryani near me | `dish` | Matches “biryani” |
| something spicy, under ₹400 | `dish`, no terms | Spicy · Under ₹400 |
| mughlai food | `cuisine` | Mughlai kitchen |
| deccan | `name` | The kitchen you named |
| tolichowki | `area` | Delivers around Tolichowki |

`describeReason()` builds it from `matched_on` and the craving the backend
actually resolved, **not** from prose about the search — so the line cannot
claim a match that did not happen. A cuisine match says "Mughlai kitchen"
rather than pretending a dish matched, which is the honest answer and also the
one that tells a diner most.

Naming a single dish in the line was rejected: three dishes matched, ranking
one of them as *the* reason is arbitrary, and the list directly beneath is
already the specific answer.

### Every dish row is its own handoff, and now looks like one

Tapping a dish opens WhatsApp with **that dish already named** — so the kitchen
does not have to open by asking what the diner wants, which is the work
discovery just did. Nothing on the row admitted this: it was the most useful
control on the card and had no affordance at all.

Each row now ends in WhatsApp's own glyph, and the fallback row — a kitchen
with no `whatsapp_phone`, which posts a question to the assistant instead —
ends in a chevron. The glyph promises **where the tap lands**, which a chevron
cannot. Verified live: Deccan's three rows are `wa.me/919000000101` links with
the dish pre-filled and unsent; Spice Route Kitchen, seeded from `menu.json`
with no number, renders buttons and a chevron.

The hover group is **named** (`group/dish`). `Message.tsx` puts a bare `group`
on the whole assistant turn for its copy control, and an unnamed `group-hover`
would have fired from that ancestor — every dish glyph on every card lighting
up on hovering anywhere in the reply.

### Verified

- **929 passed, 21 skipped.** New: `tests/discovery/test_query.py` (34),
  `tests/discovery/test_places.py`, `tests/chat/test_places.py`, and the
  invented-marker suite in `tests/chat/test_options.py`.
- **Live**, against the seeded fixtures: `best biryani near me` → Deccan Dum
  House and Spice Route Kitchen, cards before the first token, prose naming
  only those two. `prawn biryani` → no cards, and the model says it could not
  find one rather than inventing a restaurant. `Something spicy, under ₹400` →
  four kitchens, no `[[` on screen across repeated runs.
- **Browser**: cards, the `WHY` line across dish/cuisine/filter-only matches,
  expand-to-full-menu, the WhatsApp handoff pre-filled and **unsent** from both
  the footer button and each dish row, light mode, and 390px. [§30](#30)'s "light mode and 390px are
  still unverified" is now closed for this surface.

### Left to do

- **The share control is untested in the browser**; `navigator.share` needs a
  user gesture on a secure origin.
- **`/api/discovery/places` has no cache.** Every turn re-runs the same query
  for a diner who is refining, and the answers are highly repetitive.
- **`PLACE_SCAN = 240` is the same shape of problem `FUZZY_SCAN` has.** Real
  filtering belongs in the index — `pg_trgm` plus a real predicate — and both
  constants should disappear together.

---

## 35. The restaurant bot ranks by what people actually order (2026-08-21)

Two questions were asked of `agent.py`: can it offer a tappable menu on "hi",
and can it answer "what are your top 5?" from real order counts.

**The first was already built** — `welcome()` → `cat:` → `show_category()` →
`item:` → spice buttons → cart, all wired since the agent was written. It gained
one row. **The second was not, and the gap was worse than "missing".**

### The bot was already making the claim

`agent.py` printed this above its recommendation list since it was written:

> *"Here's what people order most:"*

…sorted by `not i["popular"]` — a **boolean a restaurant typed into
`menu.json`**. The composer had the same problem one layer down: `_facts` tagged
menu items `[popular]` from the same column, so the model read those tags and
called them top picks. Both were claims about customer behaviour that nothing in
the system supported.

The aggregate itself already existed and was correct — `app/api/analytics.py`
has grouped `OrderItem` by name and summed `qty` all along. It was simply
unreachable: it is scoped by `RestaurantId`, which resolves through a **console
session**, and `agent.py` holds the `X-Nokvo-Diner-Key` shared secret.

### No new intent, and that is the main scoping decision

"What's your top 5?" already classifies as a recommendation intent and already
reaches `recommend()`. **What changed is how that branch is answered, not what
the router decides.**

A `bestseller_request` intent would have meant editing `taxonomy.py`,
`exemplars.py`, the classifier prompt, rebuilding the pgvector index and
re-running the 1,500-case benchmark — and **invalidating the prompt cache**,
which [§2](#2)'s third trap identifies as most of the bill. It buys nothing:
this way the answer improves for every recommendation question, not only the one
phrased as "top 5".

What *is* read locally is the **number** — `extract_top_n`, in the file whose
docstring already says its job is *"recommendation PARAMETERS… Not
classification"*. Capped at 10, because `send_list` truncates past that silently
and a diner who asks for twenty must get ten rather than a quietly shortened
message.

### `GET /api/diner/popular`, and the counts that never leave

Behind the existing `AgentAuth`. The ranking lives in
`app/orders/popularity.py`, shared with `ReplyComposer` — the prose above the
list and the list itself must describe the same order, and two queries would
eventually disagree while a diner was looking at both.

**No count is in the payload.** Ranking happens in SQL; only the order comes
back. How much a restaurant sells is its own business and everything here is
read aloud to whoever messaged them, so "247 times" is a number this endpoint
cannot leak — there is no field for one, and
`test_the_payload_never_carries_order_volume` asserts the exact field set the
way [§29](#29) does for discovery.

Four decisions inside the query:

1. **Grouped by `menu_items.id`, not by `order_items.name`** — the opposite of
   `analytics.py`, deliberately. That is a revenue report and must still count a
   dish after the menu item was deleted, so it groups the snapshot. This
   produces a list a diner **taps to order**, so every row must still exist, be
   available, and carry today's price. `menu_item_id` is `ON DELETE SET NULL`,
   so the join drops delisted dishes for free.
2. **By quantity, not by number of orders.** Three biryanis on one bill is three
   biryanis sold.
3. **`available IS TRUE`** — a best-seller that is off today must not be offered
   when every row is tappable.
4. **Demo orders count only for a demo restaurant.** A test order against a real
   business is noise in its rankings; a demo listing's demo orders are the only
   orders it has, and excluding them would mean this can never demonstrate
   itself on the seeded data.

### `basis` is the mechanism that keeps the wording honest

The window is 30 days. All-time ossifies — a dish that sold well a year ago
stays first forever and the list stops being news — but a quiet month is not
evidence either, so the endpoint returns **what the ranking is made of**:

| condition | `basis` | the agent then says |
|---|---|---|
| ≥ 5 orders in 30 days | `recent` | "Here's what people order most this month:" |
| fewer, but history exists | `all_time` | "Here's what people order most:" |
| nothing, or the query failed | `none` | "Our kitchen's picks:" |

`_POPULAR_LEAD` in `agent.py` is a **lookup keyed on `basis`**, not a sentence
written next to the list. The agent cannot claim popularity unless the backend
found orders to claim it about, which is what stops the old false statement from
simply moving somewhere new. The window is chosen from **how many orders exist**
before the ranking runs, never from how many rows came back — a thin month that
happens to return five dishes is still a thin month.

A **filtered** list drops the claim entirely: "top 5 veg" is answered "Good
picks vegetarian:", because the ranking is real but the diner narrowed it and it
is no longer a statement about the restaurant's customers.

### The model was contradicting the list, on the same screen

Found live, and it is the same defect [§34](#34) fixed on `/dine`. Asked "what
are your top 5 best?", the reply was:

```
TEXT: Top picks from our menu: Paneer Butter Masala ₹340, Butter Chicken ₹420,
      Chicken Biryani ₹380, Chicken 65 ₹320, and Paneer Tikka ₹280.
LIST: Chicken Biryani · Chicken 65 · Paneer Tikka
```

Five invented from the `[popular]` tags, three real, both on the diner's screen.
`_facts` now carries a **MOST ORDERED** block — names in rank order, no numbers,
with the window stated — and `POPULARITY_RULES` attaches to the system prompt
only when that block exists, exactly as `PROFILE_RULES` does ([§26](#26)). A
restaurant with no history gets `NO_POPULARITY_RULES` instead: being told to
answer from a block it does not have is how a model invents one.

The rules say the `popular` tag is **the kitchen's own label and not evidence of
what sells**, and that no count may ever be quoted — the model is not given the
numbers, and inventing one is inventing a fact about the business.

Verified live after the change: *"From our Most Ordered list (last 30 days), the
top is Chicken Biryani. After that, Chicken 65 and Paneer Tikka."*

### ⚠️ `COUNTED` had been silently wrong since 2026-08-18

```python
COUNTED = (OrderStatus.new, OrderStatus.completed)   # in app/api/analytics.py
```

Written when those were the only non-cancelled states. [§27](#27) added
`preparing` and `out_for_delivery` and **nothing updated this**, so from that day
every order actually in the kitchen was missing from the console's revenue, its
order count *and* its top-items list. There were **no analytics tests at all**,
which is why nothing said so.

`COUNTED` now lives in `app/models/order.py` and **derives itself from the
enum** — every member except `cancelled`. A literal tuple cannot notice a state
added later; a derivation cannot miss one. Both callers import it.

**This moves numbers the console already displays**, upward. Confirmed by
reverting the constant and watching five of the new tests fail.

### Verified

- **966 passed, 21 skipped** (was 929). New: `tests/cart/test_popular.py` (22),
  `tests/cart/test_analytics.py` — the suite that should have existed —
  and `tests/cart/test_composer_popularity.py`.
- Both state-sensitive suites are **parametrised over the order statuses**, so a
  status added later fails loudly rather than going quietly uncounted.
- **Live**, against the test Postgres: `/api/diner/popular` returns
  `basis: "recent"` with three real dishes; "hi" leads with 🔥 Most ordered;
  tapping it returns the ranked list; "top 5 veg" filters the ranked pool and
  changes the lead line; with the backend unreachable the agent degrades to
  `basis: none`, "Our kitchen's picks:", and the static sort — a ranking that
  cannot be fetched costs a better ordering, never the reply.

### Left to do

- **`welcome()` can lose a category.** `send_list` caps at ten rows across all
  sections and truncates silently, so a restaurant with ten or more categories
  now loses its last one. The 🔥 row goes first so it is never what disappears,
  but the truncation itself is pre-existing and unfixed — a second list, or
  paging, is the answer.
- **The popularity cache is per-process** (`_POPULAR_TTL_SECONDS = 300`), like
  the menu cache above it. Two agent replicas can show rankings five minutes
  apart.
- **`RECENT_ORDER_FLOOR = 5` is a guess**, unlike the measured constants in
  [§25](#25). It has never been checked against real traffic.

---

## 36. Gupshup as an interim BSP, behind a provider seam (2026-08-21)

### Why

Meta App Review has been `PENDING` since 2026-08-16, and while it is, the Cloud
API only delivers to test recipients and people holding a role on app
`1380264684311808` ([§23](#23-live-whatsapp-path-demo-scaffolding-removed-2026-08-18)).
Everything under the API has been ready for days. **The queue is the only thing
between this product and real diners.**

A BSP removes that gate — Gupshup already holds Tech Provider status, so a
restaurant can onboard onto a WABA that has nothing to do with the pending app.
The obvious risk is that a BSP which is easy to adopt is hard to leave, and
leaving is the plan: the moment Advanced `whatsapp_business_management` is
approved, NOKVO becomes its own Tech Provider and the Gupshup margin stops being
worth paying. So this was built as **a seam that is crossed on purpose**, not as
a Gupshup integration to be ripped out later.

### The four decisions, made before any code

| Decision | Choice | Consequence |
|---|---|---|
| Onboarding method | **Embedded Signup** — the restaurant's own Meta Business portfolio owns the WABA; Gupshup is a connected solution partner | Cutover is *add a second solution partner*, not migrate a phone number. No 2FA dance, no template re-approval, no downtime. Costs onboarding friction: each restaurant needs a Meta Business account. |
| Phone numbers | **Restaurant brings its own** | Matches [§29](#29)/[§34](#34), where discovery hands a diner to the restaurant's own WhatsApp via `whatsapp_phone`. The number never belonged to NOKVO or Gupshup, so nothing about it has to be unwound. |
| Billing | **NOKVO's Gupshup wallet pays for everyone**, recovered in the ₹5/order fee | One wallet per partner account; WABAs cannot span wallets. The restaurant never sees a Gupshup invoice. |
| Catalog messages | **Deferred** | See [below](#the-catalog-question-and-why-it-is-still-deferred). |

### The finding that shaped the whole design

**Gupshup's partner passthrough speaks Meta's native format in both directions.**

- **Send** — `POST {partner}/partner/app/{appId}/v3/message` takes Meta Cloud API
  payloads verbatim. Gupshup's own words: *"raw passthrough APIs which will
  imitate Meta's format to ensure new features are rolled out faster."*
- **Receive** — a **v3 callback subscription** delivers `entry[].changes[].value`
  in Meta's own envelope — the same structure `webhook.py:handle_payload` walks.

So the seam is a **transport adapter, not a protocol translator**. Everything
that differs fits in three fields:

| | Meta Cloud API | Gupshup passthrough |
|---|---|---|
| URL | `graph.facebook.com/{v}/{phone_number_id}/messages` | `{partner}/partner/app/{appId}/v3/message` |
| Auth | `Authorization: Bearer {token}` | `Authorization: {app_token}` (no `Bearer`) |
| Encoding | JSON body | `application/x-www-form-urlencoded`, nested objects as JSON strings |

**There is no internal message format.** `app/channels/payloads.py` builds
Meta-shaped dicts and both channels send them unchanged, which is why a message
type added there works on both providers with no further work.
`tests/channels/test_registry_and_send.py::test_both_providers_carry_the_identical_message`
asserts it directly.

### `whatsapp_accounts.provider` is a column, not a setting

The single most important choice here. As a process-wide setting, the cutover
would be a flag day: every restaurant moves at once, on a deploy date, and one
bad tenant rolls everyone back. As a per-tenant column it is a per-restaurant
decision — one kitchen migrates on a quiet Tuesday, is watched for a day, and
the next follows. `settings.whatsapp_provider_default` applies **only** to a
restaurant onboarding for the first time and never moves a connected one.

### Three Gupshup limits that are real

1. **No completion webhook.** Nothing fires when embedded signup finishes.
   Onboarding state is therefore **polled** — `OnboardingReconciler`, the fourth
   loop of the `OutboxRelay`/`Notifier`/`PreferenceProjector` shape, and the only
   one that polls an external system rather than draining a queue. Without it an
   account never reaches `live` at all.
2. **The embed link is rate-limited** — valid 5 days, max **5 fresh generations
   and 40 regenerations per app**. Low enough that minting one per console page
   load exhausts a restaurant's quota during testing. It is cached on the row
   and reused until `embed_link_expires_at` passes.
3. **Gupshup callbacks are unsigned.** There is no `X-Hub-Signature-256`, so
   Meta's check does not transfer. The route is authenticated by a high-entropy
   path token compared with `secrets.compare_digest` **and** by the payload's
   `phone_number_id` resolving to a known active tenant. Both must hold; an
   unset token refuses everything.

### ⚠️ The §2 trap, generalised — and why there are two columns

`subscribed_at` records that we **called** the subscribe endpoint.
`subscription_verified_at` records that we then **read the list back and saw
ourselves in it**. They are different claims, so they are different columns, and
**only the second may promote an account to `live`.**

This is [§2](#2-traps-that-have-already-cost-real-hours)'s first trap in a new
place. Webhooks failed silently for hours because the WABA was subscribed to
Meta's own 1P app rather than to NOKVO Dine — every dashboard showed a callback
URL saved, and none showed that it was not ours. A 200 from a subscribe call
means "we accepted your request", which is a different claim from "deliveries
will arrive at your URL". `subscription_matches()` also rejects a **v2**
subscription at the right URL: v2 carries Gupshup's proprietary envelope, so
accepting it would silently reintroduce a translation layer and drop every diner
message while the account looked healthy.

### ✅ The §2 trap, verified live for the first time (2026-08-21)

`GET /{waba-id}/subscribed_apps` on the test WABA `1883338595976435`, read back
with a real token rather than trusted from a dashboard:

```
NOKVO Dine                      1380264684311808   <- the fix, confirmed
WA DevX Webhook Events 1P App   2202427980234937
```

**NOKVO Dine is subscribed.** This is the first time that has been established
by reading the list back rather than by looking at the dashboard — which is
exactly the evidence §2 says was missing when webhooks failed silently for
hours. The same read is what `ensure_subscription()` performs before promoting
an account to `live`.

Meta's own `WA DevX Webhook Events 1P App` is still subscribed alongside. That
is the WhatsApp developer console's live webhook viewer, not a third party, and
it is harmless — but it is worth knowing it is there, because it means the
dashboard's event log keeps updating whether or not our endpoint works, which
is precisely the false reassurance that made the original bug hard to see.

Test WABA state at the time: owner **NOKVO AI LLP** (`2294520288050384`, type
`SELF`), `business_verification_status: verified`, `account_review_status:
APPROVED`, one number `+1 555-197-4355` (`1342343178954784`), quality GREEN,
`CLOUD_API`, throughput STANDARD. No catalog connected, no commerce settings.

### Zero downtime came free, from a constraint that already existed

During a cutover both providers may briefly deliver the same `wamid`. The unique
constraint `uq_processed_provider_msg_id` on
`processed_messages.provider_message_id` makes the second one a no-op — and it
is deliberately **not** scoped by restaurant, so it holds "even if [a message]
somehow arrived addressed to two tenants". **No new deduplication was written.**
That is what lets the cutover be watched rather than rushed.

### What was built

| File | Role |
|---|---|
| `app/channels/payloads.py` | Meta-shaped builders + every length limit, ported from `whatsapp_api.py` |
| `app/channels/{base,meta,gupshup}.py` | `Channel` ABC, `MetaChannel`, `GupshupChannel`, `NullChannel` |
| `app/channels/gupshup_partner.py` | Partner API: token cache, app create, embed link, subscriptions |
| `app/channels/registry.py` | `provider_for(restaurant_id) → Channel` |
| `app/channels/routing.py` | `resolve_tenant(phone_number_id)` + Meta-envelope walkers |
| `app/core/crypto.py` | Fernet, with key rotation; provider tokens encrypted at rest |
| `app/models/whatsapp.py` | `whatsapp_accounts`, `whatsapp_account_events` |
| `app/onboarding/{provider,gupshup,meta,service,reconciler,migrate}.py` | The state machine, the poller, the cutover |
| `app/api/whatsapp.py` | Console: connect / status / refresh / disconnect |
| `app/api/webhooks.py` | Both inbound routes, one shared handler |
| `frontend/app/(console)/whatsapp/page.tsx` | The merchant's connect flow |

Migration `5275500d41c2`, on head `b4d17ac60f92`. Purely additive — two new
tables, no existing table touched, so every restaurant already in `restaurants`
keeps working with no row here at all.

### `app/messaging/whatsapp.py` was deleted

`WhatsAppSender` held one process-wide token and one phone number read from the
environment: **single-tenant by construction**. `app/channels/meta.py` is that
class widened past `send_text` and taking its credentials per tenant, so the
original was removed rather than kept alongside. Two WhatsApp senders in one
codebase is exactly the duplication the seam exists to prevent, and the one
nobody is looking at is the one that drifts. `Notifier` now resolves a channel
**per notification row**, which is what lets a Gupshup restaurant and a Meta
restaurant drain out of the same batch.

### The one behaviour the tests found and reasoning did not

`ProviderState.complete` originally folded `healthy` into itself. It reads
sensibly — "is this account ready" — and it is wrong: an unhealthy account still
reports full identity, so a suspended live restaurant read as *incomplete*, took
the still-onboarding branch, and **was never suspended at all**. Identity and
health are separate questions and are now separate gates, checked in that order.
Nothing about this was visible from reading the code; the parametrised status
test is what surfaced it.

### The cutover runbook

`python -m app.onboarding.migrate --restaurant <slug> --to meta_cloud [--commit]`

Dry run is the **default** — a command that can take a restaurant off the air
must not do it because a flag was forgotten. `preflight` returns **every**
blocker rather than the first, so one run tells an operator everything to fix:

- `meta-not-approved` — `settings.meta_tech_provider_ready` is False. A hand-set
  flag rather than a live App Review query **on purpose**: [§2](#2-traps-that-have-already-cost-real-hours)
  records `devtools_app_review` contradicting the dashboard, and a migration
  that can destroy a restaurant's ability to take orders must not be gated on a
  surface known to be unreliable.
- `obo-account` / `no-business-id` — no evidence the WABA belongs to the
  restaurant. Treating an OBO account as a cutover is how a number ends up
  half-migrated between two BSPs.
- `no-destination-credential` — the restaurant has not granted NOKVO access yet.
- `orders-in-flight` — real food is being cooked. Wait for the kitchen to clear.
- `not-live`, `already-there`.

There is **no force flag**. A migration that has to be forced is one whose
preconditions were wrong, and the fix is the precondition.

### Verified

```
1105 passed, 21 skipped                    backend suite, incl. 130 new
alembic upgrade head → downgrade -1 → upgrade head    live Azure Postgres
next build                                 /whatsapp renders; eslint + tsc clean
python -m app.onboarding.migrate --to meta_cloud   refuses: meta-not-approved
```

`verify_whatsapp.py` and the `webhook.py` path are **untouched**, as are
`agent.py`, `whatsapp_api.py`, `CartPipeline`, `IntentRouter`, `ReplyComposer`,
`/api/diner/message` and `OrderService`. The webhook calls `handle_message`
**in-process** rather than reimplementing it, which is what keeps one cart
implementation.

### ⚠️ Not done, and needed before a real restaurant

- **No live Gupshup account has been touched.** Every partner-API response shape
  in `gupshup_partner.py` was written from documentation, not from a real
  account. `_pick()` collects every place the envelope might vary into one
  function precisely so the first live call is a one-line fix rather than a
  hunt. **Expect to adjust it.**
- **The FastAPI inbound path replies with TEXT only.** Interactive lists, reply
  buttons and dish photos live in `agent.py`, which is stdlib-frozen and
  single-tenant by construction (`RESTAURANT_SLUG = MENU["restaurant_id"]`).
  Porting it is [§6](#6-migration-to-fastapi)'s P0 work and is not part of this.
  Until then the Gupshup path is a working text conversation, not the full
  interactive one the demo shows.
- **Config to set before this can run:** `gupshup_partner_email`,
  `gupshup_partner_password`, `gupshup_callback_token`, `public_base_url`,
  `whatsapp_credentials_key` (Key Vault `nokvo-dine-kv-82cdcc`, new secret
  `whatsapp-credentials-key` — **not yet created**). Every one of them fails
  closed while unset.
- **The unit economics have not been remeasured.** Gupshup's per-conversation
  markup lands on top of Meta's rates and changes the ₹5/order model in
  [§2](#2-traps-that-have-already-cost-real-hours). Measure it against a real
  invoice; do not estimate it.

### The catalog question, and why it is still deferred

The question that started this was whether the menu could render as a WhatsApp
catalog. It can — Gupshup supports Single and Multi-Product Messages (30 items
across 10 sections), they are session messages needing no template approval, and
on the passthrough they are just another Meta-shaped `interactive` payload, so
`payloads.products()` would drop into this seam with no new machinery.

The send side is the small half. The rest is a **Meta Commerce catalog per
restaurant** plus a `menu_items` → product sync with its own drift problem (a
dish edited in the console and a stale product in the catalog is a diner
ordering at last week's price); **catalog-to-WABA linking** and
`catalog_management`, which [§13](#13-decision-log) records as deliberately
dropped from the pending submission; and the real one — a catalog cart
submission arrives as an inbound **`order` message type**, a cart the *customer*
assembled at the *catalog's* prices. That is a second order-intake path that
bypasses `CartPipeline`, admission control ([§28](#28)), and deterministic
pricing, and it has to be reconciled against `CartService` and re-priced from
`menu_items` before it can become an order. That reconciliation is a design in
its own right, and it is worth doing once there are live restaurants whose menus
are worth syncing.

### Sources

Gupshup partner documentation, read 2026-08-21:
[passthrough APIs](https://partner-docs.gupshup.io/docs/whatsapp-passthrough-apis-for-partners) ·
[onboarding APIs](https://partner-docs.gupshup.io/docs/onboarding-apis) ·
[embed signed link](https://partner-docs.gupshup.io/reference/get_partner-app-appid-onboarding-embed-link) ·
[partner token](https://partner-docs.gupshup.io/reference/post_partner-account-login) ·
[app access token](https://partner-docs.gupshup.io/reference/get_partner-app-appid-token) ·
[OBO → Embedded Signup](https://support.gupshup.io/hc/en-us/articles/35969705621529-How-to-convert-WhatsApp-Phone-Number-onboarding-method-from-OBO-to-Embedded-Signup) ·
[WABA and wallet management](https://support.gupshup.io/hc/en-us/articles/29522963720473-WABA-and-Wallet-Management-Guide-for-Partners-onboarded-on-Gupshup-6th-March-24-onwards) ·
[single & multi-product messages](https://support.gupshup.io/hc/en-us/articles/4413103335705-WhatsApp-Interactive-Single-Multi-Product-Messages) ·
[partner portal changelog, v3 subscriptions](https://partner-docs.gupshup.io/changelog/partnerportal)

---

## 37. The menu as a WhatsApp catalog (2026-08-21)

### Why

The menu reached diners as an interactive **list**: ten rows across all
sections, 24 characters of dish name, 72 of description, no price until a row is
tapped. [§35](#35) already records the cost — a restaurant with ten or more
categories silently loses its last one, because `send_list` truncates rather
than fails.

A Meta Commerce **catalog** is what WhatsApp built for this: photo, name, price
and description per product, browsable natively, with a cart the diner fills
themselves. "View catalog" opens the whole menu instead of ten rows of it.

[§36](#36-gupshup-as-an-interim-bsp-behind-a-provider-seam-2026-08-21) deferred
this deliberately, because the send side is the small half.

### The decisions

| Decision | Choice | Consequence |
|---|---|---|
| Who writes products | **Gupshup's catalog API** | No new Meta permission, so the PENDING App Review stays untouched. ⚠️ **Unverified — see Phase 0 below.** |
| Cart submission | **Becomes our cart → bot confirms → places** | Admission control ([§28](#28)) and deterministic pricing both still apply, and there is a turn in which to ask for spice. |
| Customizable dishes | **One product; the bot asks spice afterwards** | The catalog stays the size of the menu. |
| Items with no photo | **Skipped, and the console names them** | Meta requires `image_link`. Honest about being partial rather than padded with placeholders. |

### ⚠️ Phase 0 is NOT done, and the sync half is blocked on it

The Partner Solution permissions configured on 2026-08-21 — *Message
templates*, *Phone assets*, *Send messages and make calls* — **contain nothing
about catalogs**, and Gupshup's partner documentation does not say whether a
partner can manage a client's catalog at all. No live partner account has been
available to test against.

`app/catalog/gupshup.py` is therefore a **refusing stub**, the same pattern as
`app/onboarding/meta.py`: it raises `CatalogUnavailable` naming the three
questions rather than guessing endpoints that would certainly be wrong. Three
questions, answerable in one session with partner credentials:

1. Can a partner create/read/update a catalog on a client's WABA?
2. Which endpoints, and do they take Meta's `items_batch` shape or a
   proprietary one?
3. Do catalog-to-WABA connection and commerce settings go through Gupshup or
   Commerce Manager?

**If the answer is no**, the fallback is the restaurant maintaining its catalog
in Commerce Manager. The send side and the order intake work untouched;
`sync.py` becomes a console screen listing what to upload.

The direct-to-Meta path (`app/catalog/meta.py`) IS fully implemented against
`POST /{catalog_id}/items_batch` — but it needs `catalog_management`, which
[§13](#13-decision-log) records as deliberately dropped from the submission, and
using it means amending a review PENDING since 2026-08-16.

#### ✅ The permission split, verified live (2026-08-21)

Measured against the Graph API with a real user token for app
`1380264684311808` carrying `whatsapp_business_management` +
`whatsapp_business_messaging` and **no** `catalog_management`:

| Operation | Endpoint | Permission | Have it? |
|---|---|---|---|
| **Connect** an existing catalog to a WABA | `POST /{waba-id}/product_catalogs` | `whatsapp_business_management` | **YES** |
| Read connected catalogs | `GET /{waba-id}/product_catalogs` | `whatsapp_business_management` | **YES** |
| Read/write commerce settings | `/{phone-number-id}/whatsapp_commerce_settings` | `whatsapp_business_management` | **YES** |
| **Create** a catalog, **write products** | `POST /{catalog_id}/items_batch` | `catalog_management` | **NO** |

The connect call returns `(#100) The parameter catalog_id is required` on a
token WITHOUT `catalog_management`, and `190 Invalid OAuth access token` on a
bogus one — so authorisation genuinely passes and it is only the parameter that
is missing. (Checked with a deliberately wrong token, because the same
inference was made incorrectly about Gupshup's passthrough earlier the same day
and a 4xx that looks like an auth pass often is not.)

**This makes the Phase 0 fallback much stronger than first described.** If
Gupshup exposes no catalog surface, NOKVO can still connect a catalog and
enable commerce programmatically; only the PRODUCT SYNC needs a permission we
do not have. The restaurant would upload its dishes in Commerce Manager, and
everything else — connection, commerce settings, catalog messages, order intake
— works today.

### The inbound `order` payload is a claim, not a fact

```json
"order": {
  "catalog_id": "...",
  "product_items": [
    {"product_retailer_id": "chicken_biryani", "quantity": "2",
     "item_price": "320.00", "currency": "INR"}
  ]
}
```

It is composed by the diner's WhatsApp client from whatever the catalog said
when they opened it. Three consequences, and they are the whole design:

1. **`item_price` and `currency` are ignored.** Every line is re-priced from
   `menu_items.price_paise`. The claimed price IS compared and **logged when it
   disagrees** — that difference is the only direct measurement of catalog drift
   there is.
2. **`catalog_id` is checked against the restaurant's own.** The payload names
   its own catalog; accepting that unchecked would let a cart assembled against
   one restaurant's catalog be priced and cooked by another.
3. **There is no customization field**, so a catalog cart cannot carry "medium
   spice". That is why the bot asks.

Idempotency came free: an `order` carries a `wamid`, so `IdempotencyGuard`
deduplicates it like any other delivery.

### The menu is the ONLY source of truth for the catalog

Decided 2026-08-21, and it is an invariant rather than a current arrangement:

**There is no catalog editor, and there will not be one. A dish is changed by
changing the menu.** The catalog is a projection of `menu_items` and nothing
else — not a second place where products live, not a surface anyone edits.

Three consequences, all load-bearing:

1. **Sync is one-way.** Anything edited directly in Commerce Manager is
   reverted by the next pass. That is the intended behaviour, not a limitation
   to work around, and it is what keeps a price on a diner's screen equal to a
   price in the database.
2. **Products the menu does not account for are DELETED**, however they got
   there — added by hand, left by a previous integration, or orphaned by a
   delete that failed after the catalog had already applied it. `believed`
   (`catalog_products`) cannot see those, because we never recorded pushing
   them; only `CatalogSync.run(reconcile=True)`, which asks the provider what
   the catalog actually contains, finds them. Left alone such a product stays
   orderable, at a price nobody set, for a dish the kitchen may not make.
3. **The console's catalog notice belongs on `/menu`**, which is where it is —
   the fix for a missing dish is uploading a photo, and that happens there.

The reconcile pass costs a paged listing of the whole catalog, so it is
occasional rather than every tick, and a listing that fails degrades to an
ordinary sync: being unable to check for foreign products is not a reason to
stop pushing the menu.

### Sync is a diff, and `catalog_products` is why deletes are possible

    desired = menu_items that can be products (have a photo)
    actual  = catalog_products (what we BELIEVE is in the catalog)

Creates and updates could be driven off a timestamp. **Deletes cannot**: once a
dish is removed from `menu_items` its row is gone, and nothing left in the
database knows a product was ever pushed for it. A deleted dish still orderable
in the catalog is a kitchen being asked for food it no longer makes.

`content_hash` is not an optimisation. Meta allows **100 catalog batch calls per
hour per catalog**, so re-pushing a hundred unchanged dishes because one price
moved would spend the budget on nothing — and the restaurant that edits its menu
ten times in an afternoon is exactly the one that would hit the wall.

`MenuItem.updated_at` was added for this; `created_at` alone gave no way to find
recently-edited dishes.

### Two bugs the tests found that reading the code did not

**A dish that lost its photo was deleted from our own table.** It is removed
from the *catalog* correctly, but it is still on the *menu* — so the row has to
survive as `excluded_no_image`, or the console cannot say why the dish is
missing until some later pass happens to recreate it.

**A dish that gained its first photo was emitted as an UPDATE.** It works,
because `allow_upsert` turns an UPDATE into a CREATE — but leaning on that means
assuming upsert semantics we have **not verified for Gupshup**. Operations now
match what we actually believe: CREATE when we do not think the product is
there, including after a rejection.

### Measured on the real menu (2026-08-21)

Against the live test database, with a recording provider so nothing reached
Meta:

```
Spice Route Kitchen — 13 dishes
  CREATE 2 · UPDATE 0 · DELETE 0
  excluded for no photo: 11
  second run: empty
```

**Only 2 of 13 dishes have photos.** A restaurant connecting today would get a
two-dish catalog, and that is the concrete argument for the console notice —
which lives on `/menu` rather than `/whatsapp`, because uploading the photo
happens there and a notice on a different screen from its remedy is one people
learn to ignore.

### What was built

| File | Role |
|---|---|
| `app/catalog/product.py` | `MenuItem` → Meta `PRODUCT_ITEM`, pure, with `content_hash` |
| `app/catalog/sync.py` | the diff (`plan()` is pure) and what it records |
| `app/catalog/syncer.py` | the loop — the **fifth** of this shape |
| `app/catalog/{provider,meta,gupshup,registry}.py` | the provider seam |
| `app/catalog/intake.py` | absorbing a submitted cart, and the spice/confirm follow-ups |
| `app/models/catalog.py` | `catalog_products` |
| `payloads.{catalog_message,product,product_list}` | send side — Meta-shaped, so both providers carry them unchanged |
| `GET /api/whatsapp/catalog` + `CatalogNotice.tsx` | which dishes are missing, and why |

Migrations `1bc3def94bbf` (catalog_products, `menu_items.updated_at`) and
`14363c9789c9` (catalog fields on `whatsapp_accounts`), both additive.

⚠️ `menu_items.updated_at` is added NOT NULL in two steps — a bare
`ADD COLUMN NOT NULL` fails on a populated table, and the model's `onupdate`
default does nothing for existing rows. Backfilled to `now()` rather than
`created_at`, so the first sync pushes the whole menu, which is what should
happen against a catalog that does not exist yet.

### The fallback rule

**The catalog supplements the list flow; it never replaces it.** It needs a
connected catalog, commerce settings on, and products that passed Meta's
automatic review — three things that can independently be false, which is what
`WhatsAppAccount.catalog_ready` tests. When any is, the bot uses interactive
lists. Same shape as the router's tiers and the taste graph's fallback: losing
the catalog costs a nicer rendering, never the ability to order.

### Verified

```
1173 passed, 21 skipped                   backend suite (68 new catalog tests)
alembic up → down → up ×2                 live Azure Postgres, 109 rows backfilled
python3 verify_whatsapp.py                10 passed, 0 failed
next build / eslint / tsc                 clean
live sync against the real menu           2 create, 11 excluded, second run empty
```

The end-to-end test drives `handle_inbound` with a real envelope: submit a
catalog cart → answer the spice question → confirm → assert the `Order` row
carries **menu** prices and the chosen spice. A closed kitchen refuses at the
confirm step, which is the whole reason the cart is confirmed rather than placed
on submission.

### Left to do

- **Phase 0**, which gates the sync half entirely.
- **Catalog provisioning is not automated.** `whatsapp_accounts.catalog_id`,
  `catalog_connected_at` and `commerce_enabled_at` exist and are read, but
  nothing sets them yet — creating the catalog, connecting it to the WABA and
  enabling commerce settings is still manual, and belongs in the onboarding
  reconciler with the same read-back discipline as the subscription check.
- **Nothing sends a catalog message yet.** The three payload builders exist and
  are tested, but no reply path chooses them over `list_()` — that needs the
  bot to know `catalog_ready` and prefer the catalog when it is true.
- **Meta reviews catalog items asynchronously** and can reject them.
  `ProductState.rejected` carries the reason, but the reasons are not
  predictable — expect to iterate once real dishes are submitted.
- **The 30-product MPM cap** still needs a subset rule for a restaurant with
  more than 30 matching dishes. The full catalog message has no such limit,
  which is why it is the primary surface.

## 38. The order code space was a million (2026-08-23)

### Why

`_code()` minted the diner's order reference as `"ND" + 6 random digits`, and
`orders.code` is `unique=True` **globally** — not per restaurant. That is a
space of 10<sup>6</sup> codes, total, for a table that holds every order the
platform will ever take.

The number is not merely finite, it is *smaller than the product's first-year
target*. Three consequences, in the order they arrive:

- **Collisions are not rare, they are routine.** Probability per insert is
  `rows / 10^6`. At 50,000 lifetime orders one insert in twenty collides; at
  100,000 it is one in ten; at 500,000 it is every other order.
- **Each collision costs a full retry** of `place_order` — the admission
  checks, the cart re-read, the menu-name lookup, four more queries. The retry
  reads like a guard against the impossible and had quietly become part of the
  cost of placing an order.
- **At a million rows the space is exhausted** and no retry can ever succeed.
  Order codes are financial records. They are never deleted, so the space only
  ever fills — this is a wall, not a slope.

At 50 restaurants doing 20 orders a day, the 10%-collision point arrives about
100 days in, and exhaustion inside three years. This was not a scale problem
for later; it was a correctness bug already running.

### What changed

`_code()` now draws **seven symbols from Crockford's base32** — 32<sup>7</sup> =
34,359,738,368 codes, some 34,000× the old space. A million orders leaves the
collision rate at roughly 1 in 34,000.

The alphabet excludes **I, L, O and U** on purpose. I/1, L/1 and O/0 are the
pairs people confuse when a code is read down a phone or copied out of a
WhatsApp message, and U is dropped so a random draw cannot spell something
unfortunate. What a diner quotes back has to survive being said out loud.

`secrets` replaces `random`. Nothing depends on a code being unguessable —
every lookup is restaurant-scoped and sits behind `diner_api_key` — but
`random` is a Mersenne Twister whose future output follows from enough past
values, and a predictable public identifier is a liability that costs nothing
to avoid.

### Three things this deliberately did NOT do

- **It did not scope the code per restaurant.** That is the obvious fix, and it
  is wrong here: `Notification.event_key` is `f"{order_code}:{kind}"` under a
  **global** unique constraint (§28). Codes unique only within a restaurant
  would let two restaurants mint `ND072622`, whose `ND072622:order_preparing`
  keys collide — and the second restaurant's message would be *silently
  suppressed as a duplicate*. Global uniqueness keeps that constraint honest
  with no changes. It buys nothing elsewhere either: the one real lookup
  (`service.py`) is already scoped by `restaurant_id`.
- **It did not need a migration.** `code` is already `String(16)` and the new
  code is 9 characters. Old 8-character codes stay valid and cannot collide
  with new 9-character ones.
- **It did not use a sequence.** No collisions ever, but sequential codes are
  enumerable and leak order volume to anyone who places two orders a week
  apart.

### The retry, separately

The handler caught `IntegrityError` and retried — **any** `IntegrityError`, by
recursing into `place_order` with no bound. A genuine constraint failure (a bad
foreign key, a missing NOT NULL) was therefore re-attempted as though it were a
dice roll, and would eventually surface as a recursion error rather than as
itself.

It now matches the constraint (`ix_orders_code` on Postgres,
`UNIQUE constraint failed: orders.code` on SQLite) and re-raises anything else
immediately, with retries bounded at three. Reaching three means something
other than luck is wrong, and it says so at ERROR rather than looping harder.

### Tests

`tests/orders/test_order_service.py` pins the properties rather than the
implementation, so a future "let's shorten the code" has to argue with a test:
the space is over 30 billion, the alphabet omits `ILOU`, the `ND` prefix
survives (`agent.py` matches a tapped code with `startswith("ND")`), a forced
collision still produces an order, and a non-collision `IntegrityError` is
attempted exactly once.

The collision test had to be *forced* — at 32<sup>7</sup> a natural one will
not occur inside a suite, which is the point of the widening and would also
mean the path was never exercised. Writing it re-taught §28's lesson from the
other side: the test read `first.id` *after* the retry, and the retry's
rollback had expired every instance in the session, including the one it never
touched. An expired attribute access does IO, and outside an await that is a
`MissingGreenlet`. Read what you need before the rollback, not after.

### What this does not fix

The three other limits found in the same review, none of which are urgent yet
and all of which are gated on load rather than on calendar time:

- **`pool_size` is unset** — SQLAlchemy's default 5 + 10 overflow, shared
  between request handlers and the six background loops. Saturates around
  400–600 restaurants at dinner peak, and PgBouncer belongs in front before
  replicas scale out.
- **Inbound WhatsApp work runs in `BackgroundTasks`** (`api/webhooks.py`) — in
  RAM, unbounded, and dropped on every deploy. Roughly one conversation lost
  per deploy at 50 restaurants; a hundred at 5,000. `aiokafka` is already a
  dependency.
- **`/api/analytics/summary` is an unbounded aggregate** over every order a
  restaurant has ever taken, on each console page load. A year-3 problem for a
  median restaurant, but under a year for a cloud kitchen at 300/day — the
  best customers hit it first.

Also worth recording: `chat_ceiling_per_hour` guards `/api/chat` only
(`chat/api.py`). The WhatsApp path — `webhooks.py` → `api/diner.py` — has **no
rate limit and no spend ceiling at all**, and it is the primary order channel.

---

## 39. Facebook Login for the console (2026-08-27)

Console sign-in was name + password. It now also accepts Facebook, on the same
Meta app Embedded Signup uses, with no new environment variable to set.

> **Partly superseded the same day by [§40](#40-restaurants-sign-in-with-facebook-or-not-at-all-2026-08-27).**
> Everything below about how an identity is *verified* still holds exactly.
> What changed is who may use a password and where an account comes from: a
> Facebook sign-in no longer creates one, and `POST /api/auth/signup` is gone.
> The paragraph headed "What a sign-in grants" is the part to read against §40.

### Why this is not the thing §3 ruled out

The decision log says, on 2026-08-17: *"Console auth: email + password (argon2,
httpOnly cookie JWT). Not Facebook Login — avoids adding a permission to a
pending review."* That reasoning was right and no longer applies. Embedded
Signup needs **Advanced `whatsapp_business_management`**, which is what §7's P2
still waits on. Sign-in needs **`public_profile`**, which every Meta app has by
default and no reviewer ever sees. The two flows share an app and share
nothing else.

That is also why the app is shared rather than split. **Meta user ids are
app-scoped**: the id Facebook reports is a function of the app that asked, so
signing in through a second app would hand one human a different id — and a
different console account — from the one Embedded Signup already knows.

### The three ways this could have handed out an account

**Matching on anything but the id.** Facebook display names are free text,
changeable at will. An implementation that looked up "a NOKVO account with this
name" — or with this email, which is why `identity/facebook.py` does not ask
for one — would let anyone rename themselves `nokvo-staff` on Facebook and sign
in as the superadmin of that name. Matching is on `users.facebook_user_id` and
only there. A name collision renames the *new* account; it never merges two.
`test_a_facebook_name_never_adopts_an_existing_account` is that case.

**Trusting the browser.** The SDK will happily tell the page who signed in, and
the page could post it. What the browser sends is a single-use `code` worth
nothing without the app secret; the token is minted server-side, and the
identity comes out of `debug_token` — including an app-id check, so a token
minted for somebody else's app cannot resolve to a NOKVO session. Same
confused-deputy shape as `resolve_waba`, one step more serious: the output here
is a session rather than a stored credential.

**A placeholder password.** An account made through Facebook has no password,
and `users.password_hash` became nullable rather than holding a sentinel. That
turned out to matter more than expected. `verify_password` verified against
`_DUMMY_HASH` — a real argon2 hash of `"nokvo-timing-equalizer"`, a string
written in `core/security.py` in this repository — whenever the stored hash was
falsy. With every row holding a hash that was unreachable, and `login()`'s
assert turned the impossible case into a 500. **With nullable hashes it would
have been a working password on every Facebook-only account.** The function now
returns False for a null hash and still runs the dummy verify, so the timing
property it was written for is unchanged.

### What a sign-in grants

Nothing. A first arrival creates `role=owner`, `restaurant_id=NULL` — exactly
what `signup()` creates, and `/api/auth/signup` is already open to the world,
so refusing to create here would protect nothing while stranding every rep
whose first visit is through the button. Tenant routes answer 409 for such an
account and admin routes 403. Role still comes only from
`python -m app.promote`.

> **Reversed by §40 within hours.** The reasoning above rests entirely on
> "signup is already open to the world", and that premise was removed rather
> than defended: signup was deleted, so leaving creation here would have
> reinstated an open account-minting endpoint through a different door.
> Sign-in now finds accounts and never makes them. The rest of the paragraph —
> that a session grants nothing, and role comes only from `app.promote` — is
> unchanged and is the part that mattered.

### Linking, and why the button is a trap without it

A rep whose account was made with a password and then promoted would press
"Continue with Facebook", land in a brand-new unattached `owner`, and
reasonably conclude their staff access had been revoked. `POST
/api/auth/facebook/link` attaches Facebook to the account already signed in —
the session decides which one, so there is no parameter pointing at somebody
else's row.

Unlinking refuses when the account has no password, because the alternative is
a row nobody can authenticate as, recoverable only by someone with database
access. That refusal says "set a password first", so `PUT /api/auth/password`
exists to make it an instruction rather than a dead end. It requires the
current password whenever there is one: a borrowed cookie expires, a changed
password locks the owner out.

### Where it lives

| | |
|---|---|
| Graph client | `backend/app/identity/facebook.py` — no database, mirrors `onboarding/meta.py`'s shape |
| Routes | `backend/app/api/auth.py` — `/facebook`, `/facebook/link`, `/facebook/config`, `/password` |
| Migration | `39abd1e38b90` — `facebook_user_id` UNIQUE, `password_hash` nullable |
| Popup mechanics | `frontend/lib/fb.ts`, shared with `EmbeddedSignup` so the "call `FB.login` synchronously" rule has one copy |
| Account screen | `frontend/app/account/page.tsx`, outside both route groups — it is about the account, not a restaurant |
| Tests | `backend/tests/api/test_facebook_login.py`, 36 cases |

### The one thing to verify against live Meta

The code exchange sends an **empty `redirect_uri`**, which is Meta's contract
for a code minted by the JS SDK and the single line that differs from
`onboarding/meta.py:exchange_code`. Nothing local can prove that — the test
suite drives a `MockTransport`. The first real sign-in either works or returns
`(#100) Missing redirect_uri`, and the fix is one parameter either way.

The login page also needs its domain in the app's **Allowed Domains** and
**Valid OAuth Redirect URIs**, HTTPS only — the same App Dashboard requirement
Embedded Signup has, and the same reason `localhost` will not do.

---

## 40. Restaurants sign in with Facebook, or not at all (2026-08-27)

§39 added Facebook alongside passwords. This removes the alternative for
restaurant owners, and closes the last route by which a console account could
be created by whoever asked.

    restaurant owners  ->  Facebook only
    NOKVO staff        ->  name and password

### The rule needed a way for owners to have accounts at all

An owner cannot sign up and cannot choose a password, so the account has to
come from somewhere. There is exactly one moment when NOKVO holds proof of who
a restaurant's owner is: Embedded Signup, where they sign into their own
Facebook account on the rep's laptop.

That proof was already on the wire and being thrown away. `resolve_waba` calls
`debug_token`, whose reply carries `user_id` — the owner's app-scoped id —
beside the `granular_scopes` the WABA is read from. The same app-scoped
namespace `identity/facebook.py` reads at sign-in, because it is the same Meta
app. So the call was split (`inspect_token` + `select_waba`, one round trip,
`resolve_waba` kept as their composition for the tests that pin it) and the id
carried into `Grant.owner_facebook_user_id`.

`POST /api/admin/restaurants/onboard` now creates the owner's console account
in the same transaction as the restaurant and its WhatsApp connection. **The
rep never types or communicates a credential**: the owner walks away, opens the
console later, presses "Continue with Facebook", and is in.

### Four things `provision_owner` refuses to do

Each is a version of "somebody else's account changed because a popup was
completed on a rep's laptop". Each **reports rather than raises** — a
restaurant whose owner account could not be made is still connected and still
takes orders, and failing the whole onboarding would throw away a live WABA and
a spent, single-use code over a fixable problem.

| Outcome | When | Why not just do it |
|---|---|---|
| `is_staff` | the Facebook account belongs to NOKVO staff | The rep finished their own popup — a real mistake when a laptop comes back early. Attaching would make a staff account into a merchant, and `require_superadmin` would then answer for somebody who also holds a tenant. |
| `runs_another` | it already runs a different restaurant | Moving them strips the first restaurant of its only console account. |
| `no_user` | the grant names no person | An app or system-user token authorises things without being anybody. |
| name taken | a restaurant of the same name was onboarded before | Suffixed, inside a **SAVEPOINT** — a name collision must not roll back the brand-new restaurant and WABA sharing the transaction. |

The rep is told which, on a completion screen that replaced the redirect to the
restaurant page. That redirect discarded the one fact only that response
carries, at the one moment it is useful: the owner is still sitting there.

### Why staff keep passwords

Asked and answered deliberately, not by default. Staff are the people who fix a
broken deployment, and a wrong `WHATSAPP_APP_SECRET` that locked every human
out of the platform — including whoever would repair it — is not a failure mode
worth the tidiness of one login method.

`login` therefore refuses non-staff **after** verifying the password, never
before. Refusing on the name alone would answer "is this account staff?" to
anyone who typed a name, turning the login form into a directory of NOKVO
employees. Whoever gets far enough to be refused already knew the password to
an account they own.

### The lockout this opened, and how it was closed

§39 gave every account a `PUT /api/auth/password` so that `unlink_facebook`'s
"set a password first" was an instruction rather than a dead end. Under this
section's rule that becomes a trap: an owner who set a password would hold a
credential `login` refuses, and could then unlink Facebook — `unlink` only
checks that *a* password exists — ending with two proofs and no way in,
recoverable only from the database.

Drawing the line at each operation would have meant three guards that must all
stay correct. It is drawn one level up instead: **account self-service is a
staff feature**. `password`, `facebook/link` and `facebook/unlink` all answer
403 for a non-staff account, and `/account` renders an explanation for owners
instead of controls that could never be enabled.

### `POST /api/auth/signup` is deleted

Once owners come from onboarding and staff from the CLI, an unauthenticated
endpoint that creates `users` rows serves nobody — and it was the surface the
2026-08-23 vulnerability needed. `python -m app.promote <name> --create`
replaces it, prompting for the password rather than taking it as an argument,
because an argument lives in `~/.zsh_history` and in `ps` output.

`tests/api/test_auth_role.py` was rewritten rather than deleted: "that endpoint
does not exist" is a far stronger guarantee than "that endpoint is careful",
and the cheapest way to reintroduce the 2026 hole is to add a convenient signup
route back.

### Where it lives

| | |
|---|---|
| Owner provisioning | `backend/app/identity/owner.py` |
| The id, carried | `onboarding/meta.py:inspect_token` → `Grant.owner_facebook_user_id` |
| The rule | `api/auth.py:login` (staff only) and `_staff_only` (self-service) |
| Staff accounts | `python -m app.promote <name> --create --superadmin` |
| Tests | `tests/api/test_owner_provisioning.py` (12), `test_facebook_login.py` (39), `test_auth_role.py` (10) |

No migration. `users.facebook_user_id` from §39 is the whole of the schema this
needs.

## 41. No owner had ever signed in (2026-08-28)

Onboarding became reliable and sign-in did not, so we looked at the four rows
that sign-in had ever produced:

```
id 4  failed_at 19:25:57  (#131037) WhatsApp provided number needs display
                          name approval before message can be sent
id 3  failed_at 15:37:53  (#131037) ...
id 2  delivered_at 15:28:29
id 1  delivered_at 15:25:16
```

Rows 1 and 2 are not the good news they look like. They predate §36's
accepted/delivered split and their `delivered_at` was written from an HTTP 200,
which is the exact conflation that section exists to prevent. **Nobody has ever
received a sign-in code from this system.**

Three independent defects, which is why it took a database read to see it.

### The sender was a test number

`PLATFORM_PHONE_NUMBER_ID` was documented as "NOKVO'S OWN WhatsApp number" and
was in fact `1321833801007549` — restaurant 97's, a Meta-issued **test** number,
`+1 555-484-4639`:

```json
{"display_phone_number":"+1 555-484-4639","name_status":"PENDING_REVIEW",
 "code_verification_status":"VERIFIED","quality_rating":"GREEN"}
```

`PENDING_REVIEW` is 131037, and a test number stays there — display-name review
is for numbers a business owns. So the single sender the design depended on had
never worked and could not begin to.

The design's reasoning was good and its premise was false. It argued that one
sender means one template — a template is a WABA-scoped asset and cannot be
shared — and that a code sent from a restaurant's own broken connection cannot
report that the connection is broken. Both still hold, and the platform number
is still *tried first*. What could not hold is the assumption underneath them:
**NOKVO owns no WhatsApp number**, and will not until a real one clears
business verification and display-name review.

Meanwhile every onboarded restaurant has a live, verified number sitting in
`whatsapp_accounts`. `app/identity/sender.py` spends it:

```
1. NOKVO's platform number, when configured
2. the restaurant's own connected number
```

and **"can this number send?" is answered by sending**, not by predicting. A
sender that refuses with a permanent sender-level error — 131037, 133010, 190,
200, 100 — is dropped and the next is tried inside the same request. Same
principle as §2's subscription read-back and §36's currency incident: an
acknowledgement is not evidence, and the only evidence about a number is a
send.

`payloads.py` said of the login template that "nothing in code can create
that". True of one sender, false of many, so `ensure_login_template` now
creates it on a restaurant's WABA on first use. **Authentication** is the
category that makes this practical: its body is Meta's own localised text with
no free copy to review, so it returns APPROVED without a human — and the caller
reads the status back rather than assuming it.

### One human, two spellings

```
id 97  Deccan Dum         owner_phone = '917569672503'
id 98  Nihar's biriyani   owner_phone = '7569672503'
```

The same person, twice, in two shapes. Both passed the validator, which asked
for 8–15 digits and got them. Sign-in compared the column against the digits
the caller typed, so **whether an owner could sign in, and which of their
restaurants they reached, depended on whether they typed their country code.**

`app/identity/phone.py` is now the only thing that decides what a number means:
E.164 without the `+`, the shape `whatsapp_phone` already uses and `wa.me`
requires. More than `NATIONAL_DIGITS` means a country code is already present
and the number is left alone — without that half, `14085551234` becomes
`9114085551234`, the same bug from the other side. Writes canonicalise; reads
also match legacy spellings, so no owner is locked out while the migration
lands.

### The 500 that would have been an oracle

The lookup was `scalar_one_or_none()`. One person owning two restaurants is
ordinary, and the moment both rows agreed on a canonical number — which the
migration above guarantees — it would raise `MultipleResultsFound`. A route
whose entire design is to answer an identical 202 to everything would have
answered 500 to exactly one case: a number that owns more than one restaurant.
The endpoint's own oracle, delivered by a crash.

It now picks the most recently connected and logs the ambiguity. An owner
reaching the wrong one of their two restaurants is a real gap and wants a
picker after verification; it is not a reason to fail every owner who has one.

### `ready: true` was a lie

`GET /api/auth/whatsapp/config` checked that three settings were non-empty and
answered `true` while nothing could ever be delivered. It now asks whether a
template is named and whether *any* sender exists — the platform number, or any
live connection. Both facts are about the deployment, not about the caller, so
it stays useless as an enumeration oracle.

`login_codes.sent_from` records `'platform'` or `'restaurant'`, because the two
fail for unrelated reasons: the platform number fails for every restaurant at
once, a restaurant's own number for one.

### What this does not fix

**A withdrawn Meta grant is invisible.** Restaurant 98's stored token cannot
read its own WABA — `(#100) does not exist, cannot be loaded due to missing
permissions` — while `whatsapp_accounts.status` still reads `live`.
`OnboardingReconciler` polls `POLLED = (link_sent, awaiting_meta)` only, so
once an account goes live nothing ever checks it again, and the first thing to
notice is a real send failing. Sign-in now survives it by moving to the next
sender; nothing yet *reports* it. A health sweep over live accounts is the
obvious next piece.

| | |
|---|---|
| The chain | `backend/app/identity/sender.py` |
| Canonical numbers | `backend/app/identity/phone.py` |
| Template creation | `onboarding/meta.py:ensure_login_template` |
| Migration | `b3d17c904e55_canonical_owner_phone` |
| Tests | `tests/api/test_owner_phone.py` (19), `test_whatsapp_login.py` (35) |

---

## 42. The wrong test number (2026-08-29)

§41 fixed the sign-in code path and left it still not delivering. This is the
part §41 got wrong, and it is a smaller and more embarrassing bug than the one
it was hiding behind.

**The chain was two dead numbers.** `app/identity/sender.py` tries NOKVO's
platform number, then the restaurant's own. On 2026-08-29 both refused:

| sender | id | Meta says |
|---|---|---|
| platform | `1321833801007549` (+1 555-484-4639) | `131037` — `name_status: PENDING_REVIEW` |
| restaurant 98 | `1272600789272160` (+91 75696 72503) | `(#100)` — object does not exist or no permission |

A fallback chain survives *a* dead sender. It cannot survive every sender being
dead, and §41 shipped believing the second entry was healthy because
`whatsapp_accounts.status` said `live`. Nothing had re-read it since signup.

**There was a third number the whole time.** The same platform system-user
token can read WABA `1883338595976435`, owned by NOKVO AI LLP, whose phone
`1342343178954784` (+1 555-197-4355) reports:

```
name_status: APPROVED     status: CONNECTED     nokvo_login_code: APPROVED
```

`PLATFORM_PHONE_NUMBER_ID` was pointed at the wrong one of two test numbers.
The entire outage — every 131037, the whole of §41's sender chain, the
migration, the two-spellings investigation — sat on top of one wrong id in
`.env`. The fix is that id.

```
PLATFORM_PHONE_NUMBER_ID='1342343178954784'
```

`login_codes` id 5 is the first row this system has ever written with a
`message_id` and no `failed_at`, `sent_from: platform`.

**The check that would have caught it on day one**, now recorded in
`app/core/config.py` and `.env.example`:

```
GET /v23.0/<PLATFORM_PHONE_NUMBER_ID>?fields=display_phone_number,name_status
```

Only `APPROVED` and `AVAILABLE_WITHOUT_REVIEW` can send. Everything else
refuses with 131037 and produces no other symptom: the route still answers
202, the console still says the code was sent, and nothing arrives. It is a
one-field GET and it was never made.

**A display name under review is spent.** `POST /<PNID>?new_display_name=…`
answers `(#2015347) Display name can't be edited while it is being reviewed`.
Review completes automatically only on reaching a higher messaging limit, and
the number cannot earn one because 131037 blocks the sending that would. There
is no way out of that loop — pick a different number rather than trying.

**This is not a deployment.** A Meta test number reaches only the five
recipients on its API Setup allow list. Sign-in now works for the developers on
that list, and for a real restaurant owner it will fail in a way that looks
exactly like the outage above: 202, no message, `failed_at` set. NOKVO still
needs a real number on a verified business before an owner who is not us can
sign in.

**Still true and still unfixed.** Restaurant 98's grant on WABA
`4399441257052944` is withdrawn — its stored token's `granular_scopes` now name
`2898149430536395` instead — while its row still reads `live`.
`OnboardingReconciler` polls `link_sent` and `awaiting_meta` only, so a live
account is never re-checked and nothing in the product notices a withdrawn
grant. That is what let §41 mistake a dead fallback for a healthy one.

| What | Where |
|---|---|
| The id that was wrong | `backend/.env` `PLATFORM_PHONE_NUMBER_ID` |
| The check | `backend/app/core/config.py`, `.env.example` |
| The chain | `backend/app/identity/sender.py` |
| Evidence | `login_codes` id 5, `sent_from: platform` |

---

## 43. An order can finally say where it is going (2026-08-29)

Phase A of the cart-and-address plan. Before this, **no NOKVO order carried a
delivery address** — `orders` held four money columns, the diner's WhatsApp id
and its lines, and nothing about the destination. The kitchen found out by
telephone, or did not.

The schema had already noticed. `RejectionReason.cannot_deliver` renders as
*"they can't deliver to that address"* — a rejection reason for something
nothing had ever asked for.

### Taken once, remembered, changeable

Three requirements, and the third is the one that gets dropped. An address book
with no escape hatch is a diner permanently delivering to the office because
that is where they were the first time they ordered.

```
tap "Place order"  ->  nothing saved   ->  "Where should we deliver this?"
                       one saved       ->  [Yes, deliver here] [Somewhere else]
                       several saved   ->  a list, newest first, + "Somewhere else"
```

Asked at checkout and **nowhere earlier**: everything before that point is a
diner browsing, and asking a stranger for their home address to look at a menu
is how you lose them.

### Two tables, on purpose

`diner_addresses` is the book. **Tenant-scoped**, which is a refusal rather than
a default: the obvious home for a person's address is `diners`, deliberately the
only table in this schema with no `restaurant_id`, whose docstring says why that
exception is narrow — *"nothing tenant-owned lands in this table"*. A home
address is not a taste vector. A diner who gave it to one kitchen has not given
it to every kitchen on the platform, and making it platform-wide would be a
privacy decision taken by a schema choice instead of by a person.

`orders.delivery_*` is a **snapshot**, exactly as `order_items.name` and
`price_paise` are. A diner who edits "Home" next month must not silently rewrite
where last month's order went. `diner_address_id` is provenance only,
`ON DELETE SET NULL`, and deletion is soft.

### Verbatim, not parsed

Nothing calls Google yet — that is Phase C. A typed address is stored exactly as
written and `latitude`/`longitude` stay null. It is tempting to pull a six-digit
PIN out with a regex and it would be right most of the time; most of the time is
the problem, because a wrong PIN in a column that looks authoritative is worse
than an empty one. Same rule `app/menu/importer.py` applies to a price it cannot
read: a null makes somebody look, a guess does not.

### The stage, and why it exists

`DinerSession.stage = "await_address"` is read in `app/api/webhooks.py` **before
the router**, for the same reason menu taps are. "Flat 402, Sai Residency, Road
No 5" is not a question about food; the classifier scores it `unknown` and the
composer answers it with prose about the menu. The stage is only set while a
diner has actually been asked, so it cannot swallow an ordinary message — and it
is deliberately *not* cleared when an answer is too short, so a second attempt is
still read as an address.

### Two bugs found while building it

**`remember()` was going to hold the address inside the order's transaction**, so
a refused order left no address behind. Tidy, and wrong: a diner whose order was
refused because the kitchen had closed still told us where they live. It also
hid a trap — `place_order` rolls back and retries on an order-code collision, and
an address flushed but uncommitted inside that transaction would vanish under the
retry, leaving `diner_address_id` pointing at nothing. One order in 34,000; never
reproducible. It commits independently now.

**The code-collision retry dropped the new argument.** `place_order` recurses on
collision and the recursive call did not forward `address=`, so the retried order
would have been placed with no destination.

### What was untested and now is not

`CartNavigation` — the entire tap-to-checkout path — had **no tests at all**.
Changing checkout's behaviour broke nothing, which is how that was discovered.
`tests/cart/test_delivery_address.py` (24) covers the address behaviour and the
checkout behaviour underneath it, including the tenancy case: tapping
`addr:use:<another diner's id>` orders nothing.

| What | Where |
|---|---|
| The book | `backend/app/models/address.py`, `app/chat/address.py` |
| The snapshot | `Order.delivery_*`, `DinerAddress.snapshot()` |
| Asking | `app/chat/render.py:ask_for_address`, `navigation.AddressNavigation` |
| Dispatch | `app/api/webhooks.py` — `addr:` taps and `ADDRESS_STAGE` text |
| Migration | `c7e21a4f9d30_delivery_address` (upgrade and downgrade both run) |
| Tests | `tests/cart/test_delivery_address.py` (24) |

**Not in this phase.** Google Places and the disambiguation list (C);
`delivery_radius_km` and the distance check, which were listed under A in the
plan but have no reader until coordinates exist — a column with no reader and a
console field that changes nothing is worse than a deferred one. The stdlib demo
agent and `POST /api/diner/order` still place addressless orders; `address` is
optional in `OrderService` and required by the conversation, which is where the
rule belongs.

---

## 44. The address moves into the Flow (2026-08-29)

Phase B. The cart Flow becomes an **order** Flow: quantities on one screen,
delivery address on the next, one submit. Still **static** — no data-exchange
endpoint, no RSA keypair, no encryption, and no new route in the application.

### Two screens, and no `If`

```
CART  ──navigate──▶  ADDRESS  ──complete──▶  nfm_reply
8 qty slots          saved picker (visible)
notes                new-address fields
                     "save this address"
```

The obvious way to show the new-address fields only when they are wanted is
`{"type": "If", "condition": "${form.choice == 'new'}"}`. **Not used.** Meta's
error catalogue says a condition's operand must be a boolean — *"Expected single
operand to be a boolean"* — and gives no example of a comparison inside one.
This JSON is validated by Meta on upload and nowhere else, so an unproven
construct is a deployment that fails at the last step.

Instead: `visible` bound to a plain boolean from `data`, which is the construct
this codebase has already had Meta accept (`validation_errors: []` on flow
`1529431942288376`). Both controls are always present; the picker is hidden when
there is nothing saved.

**Which means typed text has to win.** The radio arrives pre-selected and nothing
unselects it, so a diner who picked "Home" and then typed something else would
have their typing silently ignored if the selection were authoritative.
`read_address` encodes that rule in one place.

### The bridge between screens is the only one there is

With no endpoint, a `navigate` payload is the *only* way data reaches the second
screen. So everything ADDRESS renders is declared on CART as well, and forwarded.
`_CARRIED` and `_address_data()` exist so the three copies — CART's data model,
the payload, ADDRESS's data model — are generated from one source rather than
maintained by hand.

Practical consequence: the saved-address list travels in the send payload, so it
is capped at five.

### Flow provisioning, at last

`cart_flow_id` had been set by hand exactly once, on restaurant 1 — which is why
97 and 98 were null and the flow reached nobody. `ensure_order_flow` is
idempotent **by name**, because a stored id changes when a WABA is replaced and
matching on it is how a WABA ends up with two flows called the same thing.

Meta's API is asymmetric and so is the code: create takes `flow_json` inline,
update takes multipart form-data at `POST /<FLOW_ID>/assets` — *"the file must
be attached as form-data"*. `_request` gained `data`/`files` for that one
endpoint.

**Read the write back.** A flow with a broken layout comes back as HTTP 200 with
`validation_errors` in the body. A caller that checked the status code would
store the id of a form that renders blank on a diner's phone. Provisioning
refuses to save the id when errors are present, and never publishes — publishing
is one-way, Meta's words being that a published flow *"cannot be deleted or
updated afterwards"*.

### A bug the new tests caught immediately

`CartFlow.offer` still passed `flowmod.SCREEN`, renamed to `CART` when the second
screen arrived. **The whole suite passed with it broken**, because — like
`CartNavigation` before it — the Flow had *no tests at all*. Every flow send
would have raised `AttributeError`.

### Testing Flow JSON without a network

`tests/cart/test_order_flow.py` walks the generated JSON and asserts the
invariants Meta's own error catalogue describes: every `${data.x}` resolves on
its screen (`INVALID_SCREEN_DYNAMIC_DATA`), every `${form.x}` names a component
on it, the navigate payload fills every field the next screen declares, no
component property is an empty string (invalid since 6.0), no duplicate names in
a Form, and — guarding the architecture itself — no `data_api_version` or
`data_exchange` anywhere.

It is not a substitute for uploading. It is the part that can be checked on
every commit for free.

| What | Where |
|---|---|
| The JSON | `backend/app/chat/flow.py` |
| Submission | `navigation.CartFlow.submitted` / `_address` |
| Provisioning | `onboarding/meta.py:ensure_order_flow`, `service.py:_provision_order_flow` |
| Tests | `tests/cart/test_order_flow.py` (23), `tests/channels/test_order_flow_provisioning.py` (9) |

### Verified against Meta

Uploaded to WABA `1883338595976435` and accepted:

```
1977972403160010   DRAFT   NOKVO Dine order   json_version 7.0   validation_errors 0
```

No `data_api_version` and no `endpoint_uri` in the read-back, which is the
architecture confirming itself. Running provisioning a second time took the
multipart `/assets` update branch, returned the same id and created no duplicate
— so both halves of `ensure_order_flow` are exercised against the real API, not
only against a fake.

`whatsapp_accounts.cart_flow_id` for that WABA now points at it. Restaurants 97
and 98 are still null: 97's WABA has never been provisioned, and 98's grant is
still withdrawn, so nothing can reach it.

### A draft flow is delivered to almost nobody

The first send of the flow was accepted — HTTP 200, a `wamid` — and never
appeared on the recipient's phone. Nothing was wrong with the number: this WABA
had delivered **137 of its last 137** messages, and the two login codes sent the
night before show `delivered=2` in the same analytics bucket.

**A flow in DRAFT is delivered only to a recipient whose WhatsApp number belongs
to a Meta account holding a role on the app.** `GET /<APP_ID>/roles` returns
exactly one — a single administrator. Every other recipient gets an accepted
response, a message id, and silence.

Meta states the same constraint from the other side. Sending an unpublished flow
without the flag is refused outright:

```
(#131009) Sending a flow in a draft state requires setting the mode to 'draft'.
```

So `mode: draft` is not a testing convenience — it is a declaration that this
message is for insiders only, and the API gives no hint that anyone else was
excluded.

**`navigation.py` had it backwards in a comment**, claiming publishing was
"blocked by Meta integrity on this WABA". It was not: the business is verified,
the flow validated clean, and `POST /<FLOW_ID>/publish` succeeded first try.
Flow `1977972403160010` is now `PUBLISHED`, its FLOW health entity `AVAILABLE`,
and `CartFlow.offer` sends `draft=False`.

**The consequence to remember.** `ensure_order_flow` creates flows as DRAFT and
never publishes — publishing is a decision, not a side effect. A newly
provisioned tenant therefore has a flow that cannot be sent until somebody
publishes it, and provisioning is now a two-step operation. The failure mode is
at least honest: Meta refuses with 131009 rather than swallowing the message.

**Accepted is still not delivered.** Twice in one day a send was reported as
working on the strength of a 200 and a message id. The `statuses` webhook is the
only thing that knows, and with no tunnel running it is not being received —
`analytics` lags by hours, so it does not close the gap either.

Suite: 1656 passed, 21 skipped.

---

## 45. Google, and the refusal that happens first (2026-08-29)

Phase C, the last of the three. An address a diner types now gets looked up on a
map, and a restaurant can say how far it will drive.

### Google is a dependency of a nicety, never of ordering

This is the rule the whole phase is built around, and roughly half of
`tests/cart/test_address_resolution.py` is that one sentence in its various
disguises. Every way Google can fail — no key configured, a timeout, a 429, a
lane it has never heard of, a details call that comes back without coordinates —
ends the same way: **the address is stored exactly as the diner typed it and the
order is placed.** A mapping API having a bad afternoon may not stop somebody
buying dinner.

`app/chat/places.py` therefore never raises. Every failure returns `[]` or
`None`, and `configured is False` is deliberately indistinguishable from "Google
found nothing" — which is what lets this ship before the key exists.

### Type, then confirm — never auto-pick

```
typed address ──▶ Places autocomplete ──▶ list message ──▶ tap ──▶ Place Details
                  (biased to the kitchen)                          coordinates
```

Even a single confident-looking match is confirmed. A tap is cheap; food at the
wrong address is not. And **"Use what I typed" is always the last row** — not a
courtesy: Google does not know every lane in Hyderabad, and its tidy version is
sometimes worse than the diner's own directions to the gate.

`locationBias`, not `locationRestriction` — a restriction hides an address the
diner genuinely means and leaves them stuck.

**The diner's words stay the address.** `raw` is never overwritten with Google's
`formattedAddress`; the two sit side by side, because they disagreeing is
information and the diner's version is what matches the name on the building.

### The session token is a billing mechanism

Autocomplete calls sharing a session token, plus the Details call that closes
it, are billed by Google as **one** session. The token is minted when the search
starts, carried on `DinerSession.pending_flow`, and passed to the Details call
after the tap. Get it wrong and the results are identical and the bill is not —
which is why there is a test asserting the two calls share a token.

### The radius, on the one path every order takes

`too_far` is checked in `CartNavigation.place`, which is the single choke point
for all four routes in: flow submission, saved-address tap, typed address, and a
Google-resolved pick. One check covers them all, and none of them can be added
later without it.

**Three ways to answer "deliver it", and they are the same answer on purpose:**
no radius set, no restaurant coordinates, or no address coordinates. A missing
input must never become a refusal — that would turn "we have not geocoded you
yet" into "we do not deliver to you", which is the failure this check exists to
prevent, arriving from the other direction. Zero is read as unset too; a
restaurant that wants to stop delivering turns off `accepts_orders`.

The refusal names both numbers — *"about 19 km away, and Spice Route Kitchen
delivers up to 8 km"* — because "we don't deliver there" invites an argument and
a fact does not. No order row is created and the cart survives.

This is `RejectionReason.cannot_deliver`, which has existed since long before an
address did, finally arriving as a refusal instead of as a kitchen's discovery
an hour into a delivery window.

### A legacy address gets geocoded on next use

An address saved before this existed has null coordinates. Re-typing it now
resolves it and **updates the row rather than duplicating it**, so a diner who
has been ordering for months starts being radius-checked without retyping
anything.

### What was extracted rather than copied

`_distance_km` moved out of `app/api/discovery.py` into `app/core/geo.py`.
Discovery answers "how far is this kitchen from me"; delivery asks the same
question backwards. Two haversines in one codebase agree until somebody tunes
one of them.

| What | Where |
|---|---|
| Google client | `backend/app/chat/places.py` |
| Resolver + radius | `app/chat/address.py` — `AddressResolver`, `too_far` |
| Shared distance | `app/core/geo.py` (moved from `api/discovery.py:166`) |
| Confirmation list | `render.confirm_address`, `render.too_far_to_deliver` |
| Dispatch | `navigation.AddressNavigation._picked`, `addr:pick:` |
| Radius gate | `navigation.CartNavigation.place` |
| Migration | `d4f83b1c6e27_delivery_radius` (upgrade and downgrade both run) |
| Console | `delivery_radius_km` on `RestaurantForm` |
| Tests | `test_address_resolution.py` (17), `test_places_client.py` (15) |

**Not yet configured.** `GOOGLE_PLACES_API_KEY` is unset and every restaurant's
`delivery_radius_km` is null — 15 of 15 — so today this behaves exactly as Phase
A did. Both are switches, not deployments.

Suite: 1688 passed, 21 skipped.

---

## 46. A dish can finally say how it varies (2026-08-29)

Phase A of the customizations plan: the data model, the pricing, and the console
editor. No WhatsApp change yet — options are settable through the API, priced by
the cart, and visible in the console.

### What could not be described before

`MenuItem.customizable` is a `list[str]`, and in the whole history of this
codebase the only member anyone ever put in it is the literal `"spice"`, tested
by five expressions of the form `"spice" in (item.customizable or [])`. No
option list, no price, no required flag, no cardinality. The three spice levels
were hardcoded in **four** places in two different value sets, behind four
different reply-id grammars, none derived from the others.

A Peri Peri Chicken Burrito with a choice of sauce, extra fillings at +₹40, and
a spice level was one row with a flag. The sauces did not exist.

### ⚠️ The compliance boundary

Options are the first thing in this system that can change what a line costs,
and they arrive from a device the restaurant does not control.
`app/models/cart.py` states the property they had to be built without breaking:

> `unit_price_paise` … is always written from `menu_items.price_paise` and never
> from a caller, which is why no command object in `app.cart.commands` carries a
> price field at all: an invented price is unrepresentable rather than merely
> rejected.

So **the wire carries option ids and the server does the arithmetic.**
`app/cart/options.py:price_options` loads `menu_options.price_delta_paise`,
refuses an id that does not belong to the dish, refuses an unavailable option,
and refuses a group outside its own min/max. `tests/cart/test_options.py` is
mostly one question asked several ways: can a client make this cart cost
something the restaurant did not set?

A test asserts directly that `CartService` still exposes no `price` parameter on
any write.

### The shape

Two tables rather than JSON on `customizable` — an option needs a stable id to
be priced by, and a price belongs in a queryable column.

```
menu_option_groups   title, min_select, max_select, sort_order
menu_options         name, price_delta_paise, available, is_default
```

**`min_select >= 1` IS "required".** There is no separate flag, because two
fields that must agree are a bug factory. Deltas are **signed** — "small, −₹30"
is a real menu line — and the line total is floored at zero, because nobody is
paid to eat.

`cart_items` and `order_items` each gain `options_paise` and an `options`
snapshot. Keeping the add-on total in its own column is what lets
`unit_price_paise` keep meaning exactly what its docstring says, and it closes
`app/orders/service.py:289` — the one line that projected the cart's whole
customization dict down to a single `spice` string, dropping every other choice
a diner made and paid for between the cart and the kitchen ticket.

### Four bugs found by writing the tests

**`variant_key` was widened to the wrong number.** 400 looked generous next to
the old 200 and is 259 characters short: six groups of ten options at nine-digit
ids is 659. Overflowing would not raise — `String` truncates — and two different
orders would have folded into one cart line. The width is now *derived* from the
caps (`MAX_VARIANT_KEY`), not chosen.

**The existing customizations bound would have refused a legitimate order.**
`CartProposal._bounded` capped a value at 64 characters, correct when the only
value was `"hot"` and wrong the moment a multi-select group's value became ten
joined ids (99 chars). Meanwhile `AddItemIn.customizations` — the caller-facing
body — had **no bound at all** and reached `variant_key_for` unchecked. One
derived `bound_customizations` now serves both.

**PATCH dropped nested defaults.** `model_dump(exclude_unset=True)` is
recursive, so a group sent without `min_select` arrived missing the key and
raised `KeyError` on a payload the schema had already accepted.

**PATCH answered with a stale read.** Deleting every group and re-reading
returned the identity-mapped item with its old collection — a stale read that
looks exactly like a failed delete. `populate_existing=True`.

And in the console, a `useRef` read during render for the invalid-price border:
it would never have re-rendered, so the error state would have appeared only on
some later unrelated update.

### Spice, migrated

72 dishes converted. `menu_items.spice` is untouched — that column is the dish's
own heat, which discovery filters on and the taste graph maps; it merely shares
a word with the question asked of a diner. `customizable` keeps its `["spice"]`
value as a legacy mirror so the stdlib demo agent (README §5/§6) keeps working,
and `OrderItem.spice` is still written, now via `_spice_of`, which reads
whichever vocabulary the line actually used.

### The console

`components/menu/OptionGroupEditor.tsx` is **the first repeatable-row editor in
this console** — `ChipInput` is the only other add/remove list and its element
type is a bare string, keyed and removed by value, so it cannot survive two rows
that are blank or identical. Which is the normal state of a half-typed option
list. Every row carries a client-side `uid` that never reaches the API.

| What | Where |
|---|---|
| Model | `backend/app/models/menu_option.py` |
| Pricing | `app/cart/options.py` — `price_options`, `needs_customization` |
| Spice vocabulary | `app/cart/spice.py` (was four copies) |
| Migration | `e9c4a17b52d8` (upgrade, downgrade and re-upgrade all run; 72 groups) |
| Console | `components/menu/OptionGroupEditor.tsx`, `MenuItemDialog.tsx` |
| Tests | `tests/cart/test_options.py` (31), `tests/api/test_menu_options.py` (12) |

`POST`/`PATCH /api/menu/items` had **no tests at all** before this — the
console's only write path to the menu, unexercised.

Suite: 1732 passed, 21 skipped.

**Next.** Phase B puts a CUSTOMIZE flow in front of the diner; Phase C teaches
the extractor to pre-tick options from language and replaces the catalog's
"empty customizations means unasked" proxy with `needs_customization`.

---

## 47. The dish asks its own questions (2026-08-29)

Phase B. A dish with customization groups now shows a card, and a diner chooses
in a WhatsApp Flow — or in reply buttons when a Flow cannot be sent.

```
tap a dish ──▶ has groups? ──no──▶ added, as before
                   │
                  yes
                   ▼
    [Choose options] [As it comes] [See menu]
          │                └──▶ the restaurant's defaults, priced and validated
          ▼
    CUSTOMIZE flow ──▶ nfm_reply ──▶ price_options ──▶ added
          │
          └── no flow id / too many groups / (#139000) at send
                       └──▶ reply-button picker, one question per turn
```

**"As it comes" is withheld when any group is required.** That is what required
was chosen to mean: there is nothing coherent to default to, so the diner has to
look.

### A second flow, not a second screen

The order flow is `PUBLISHED`, and `ensure_order_flow` refuses to update a
published flow because Meta says one "cannot be deleted or updated afterwards".
Adding a CUSTOMIZE screen would have meant minting a replacement order flow and
repointing `cart_flow_id` — for a screen reached when a dish is *added* rather
than when a cart is checked out, with its own lifecycle and a far higher change
rate. `whatsapp_accounts.customize_flow_id` is its own column, published
independently.

One `nfm_reply` handler now serves two flows, and a submission carries nothing
saying which form it came from. So the `kind` is recorded beside the token when
the flow is **sent**, and `_flow_submission` routes on it.

### ⚠️ Two slot pools, because a component is one kind or the other

A group is single- or multi-select; a `RadioButtonsGroup` cannot become a
`CheckboxGroup`. The tempting fix is one CheckboxGroup pool with
`min-selected-items`/`max-selected-items` bound to `${data.*}` — and binding a
cardinality to dynamic data is **unproven**, in a file whose only validator is
Meta's uploader. Same bet `flow.py` refused to make on `If`.

So the screen declares `MAX_GROUPS` of each and hides the twin. Twelve
components, at most six visible.

**Meta accepted it first try** — flow `1549752520286379`, `validation_errors: 0`
— which also proves the array-typed `init-values` for CheckboxGroup and
`data-source` bound to dynamic data, both of which were guesses until uploaded.

### A required group is not pre-answered for the diner

Pre-selecting the first option would make "required" mean *you got Regular
because you did not look* — the behaviour explicitly rejected when this was
planned. Only an option the **restaurant** marked `is_default` is pre-ticked;
that is their choice, not ours. A required group left empty is refused by
`price_options`, which names the group.

### Prices ride the labels and nothing else

`"Peri peri  +₹40"` is built server-side from `menu_options.price_delta_paise`.
The submission carries ids; `price_options` re-reads the price. A free option
says nothing, because "+₹0" reads as a charge that did not happen. Sold-out
options are dropped rather than greyed out — a Flow cannot say *why* a choice is
disabled, and offering one that will be refused is worse than not offering it.

### The spice picker is gone

`render.SPICE`, `render.SPICE_LEVELS` and `dish_card(ask_spice=)` are deleted.
They were one of **four** copies of the same three strings, behind four
different reply-id grammars, none derived from any other. What survives is
`app/cart/spice.py`, which exists solely to keep `OrderItem.spice` populated for
the five readers that predate groups. The catalog's copy goes in Phase C.

### A bug the tests caught immediately

`render.offer_customization` returned a bare payload where every other
navigation handler returns `list[dict]`, so `replies[0]` indexed a dict and
raised `KeyError: 0` — on the first tap of every customizable dish.

| What | Where |
|---|---|
| Flow JSON | `backend/app/chat/customize.py` |
| Entry + fallback | `app/chat/render.py` — `offer_customization`, `option_picker` |
| Orchestration | `navigation.CustomizeFlow` |
| Two-flow routing | `app/api/webhooks.py` — `_flow_submission`, `_send_customization` |
| Provisioning | `onboarding/service.py:_provision_customize_flow` |
| Migration | `f2b6d09e3a41` (upgrade and downgrade both run) |
| Tests | `tests/cart/test_customize_flow.py` (26) |

Suite: 1758 passed, 21 skipped.

**The flow is DRAFT.** `ensure_order_flow` never publishes — publishing is a
decision, not a side effect — so it currently reaches only accounts holding a
role on the app, and `_send_customization` falls back to buttons for everyone
else. Publishing is one `POST /<FLOW_ID>/publish` when wanted.

---

## 48. Language, and the catalog's broken proxy (2026-08-29)

Phase C, the last of the customizations plan. A typed order now reaches the same
questions a tap does, with the diner's own words already ticked, and the catalog
stops asking about spice specifically.

### "peri peri burrito with extra cheese" did not resolve at all

`ReferentResolver._match` requires **every** reference token to appear in the
item's name, so the trailing words made the whole thing match nothing — the dish
was unresolvable, not merely uncustomized. `split_modifiers` cuts at the first
of `with / without / add / plus / extra / no / hold / minus`, sends the head to
the resolver and carries the tail as `CartProposal.modifier_text`.

Still words. A proposal has never carried an id or a price and still does not;
turning the tail into option ids happens after resolution, because an option
name means nothing without a dish.

### ⚠️ Negation is the expensive direction

"no onions" **names onions**. A naive match pre-ticks an *Onions* option in an
"Extra fillings" group and charges for the exact thing the diner asked to leave
out. Negated segments are consumed first and dropped entirely —
`app/discovery/query.py` records the same rule for spice, where getting it
backwards "serves a chilli dish to someone who asked to avoid one".

Matching is a token-subset test in one direction only: every word of the
**option** must appear in what the diner said. So "cheese" selects *Cheese* and
not *Cheddar cheese* — the other direction charges for something more specific
than they named.

Sold-out options are never inferred, and an inference is clipped to the group's
own `max_select`, because a guess that builds a selection `price_options` will
refuse produces a refusal the diner cannot explain.

### Infer, but confirm before pricing

`Effect.needs_options` is a new pipeline outcome: the dish was resolved and
**nothing was added**. The diner gets the card a tap produces, or the flow with
their words pre-ticked and editable. What they said beats the restaurant's
default, because a default is a guess about everyone and their words are about
this order.

This also closes a hole Phase B left: a typed order for a dish with a *required*
group used to walk past the questions and get refused by `price_options`, so the
diner saw an error instead of the choice they were entitled to.

### The catalog proxy, and where the invariant actually lives

`_next_uncustomized` found work by asking **"is `customizations` empty?"** — a
proxy for "have we asked yet" that was true only while spice was the sole
customization and every dish with one had to answer. It breaks the moment a
group is optional: a diner who was asked and declined leaves the dict exactly as
empty as one who was never asked, so the chain would ask forever.
`needs_customization` compares against the dish's **required** groups instead.

Building that surfaced a genuine collision. Phase A made `price_options` refuse
a required group at **add** time — correct for the chat path, which asks before
adding — and the catalog does the opposite: the payload already carried the
dishes, so it adds first and asks after. Enforcing at add made that flow
impossible.

The invariant was in the wrong place. It is not "no cart line is incomplete" but
**"no order is placed with a required question unanswered"**, so
`add_item(require_complete=False)` exists for that one caller and
`OrderService.place_order` raises `IncompleteOptions`, naming the question and
the dish. A cart may be incomplete; an order may not.

`cat_spice:<slug>:<level>` became `cat_opt:pick:<group>:<option>`, rendered by
the same `render.option_picker` the chat fallback uses — one renderer, two
prefixes, because the catalog answers a line **already in the cart** and has to
remove-and-re-add rather than add. `AWAIT_OPTIONS` keeps its stored string value
so a session mid-flight across the deploy is not stranded in a stage nothing
recognises.

| What | Where |
|---|---|
| Language → ids | `backend/app/cart/infer.py` |
| The diversion | `app/cart/pipeline.py` — `Effect.needs_options` |
| Pre-ticking | `customize.screen_data(..., inferred)`, `CustomizeFlow.from_outcome` |
| Catalog | `app/catalog/intake.py` — `next_uncustomized`, `_apply_option` |
| The invariant | `OrderService.place_order` — `IncompleteOptions` |
| Tests | `tests/cart/test_infer_options.py` (21) |

Suite: 1779 passed, 21 skipped.

**Still not done.** Editing a line's options after adding — `CartUpdate` carries
no customizations and `resolver._names_for` returns bare item names, so two
variants of one dish are indistinguishable to "make the biryani hot". Remove and
re-add is the answer for now; it was named out of scope when this was planned
and still is.

---

## 49. A delivery router, and two ways of getting scoring wrong (2026-08-29)

Phase A of the delivery plan: the courier seam and the router, with no network
in it. Nothing dispatches yet — this is the part that decides.

### What did not exist

Grep the backend for *courier*, *rider*, *dispatch* or *driver* and the only hit
was `app/chat/dispatcher.py`, which picks an LLM. `OrderStatus.out_for_delivery`
meant "a human pressed a button", and the diner was told *"🛵 Order ND… is on
its way to you"* — a sentence naming no courier, no ETA and no tracking link,
because there was nothing to name.

### The third provider seam

`app/delivery/` follows `app/channels/` and `app/catalog/`: an `abc.ABC` with
`name` and `configured`, an exception carrying `permanent`, and no database
inside a provider. One difference shapes everything — those registries answer
*which* provider serves a tenant, and this one answers *which of several should
carry this order*, so `couriers_for` returns a **list** and there is a router
above it.

Returns `[]` rather than a null object, following the catalog rather than the
channel: an unsendable message must wait, an undispatchable order should fall
back to the restaurant's own rider and the flat fee.

⚠️ **`DeliveryStatus` is not `OrderStatus`.** `COUNTED`
(`app/models/order.py:72`) derives revenue and analytics *from* the order enum,
so a courier state added there would silently rewrite the books.

### ⚠️ Two ways the scoring was wrong, both found by writing the tests

**A weighted sum of ratios is unstable.** The first formulation was
`w_cost·(fee/best) + w_eta·(eta/best) + w_rel·(1/reliability)`. Every term is
relative to the winner, so **adding a third courier can reorder the first two** —
a ranking that changes because somebody else turned up is one nobody can reason
about. `1/reliability` also explodes toward infinity as reliability falls, making
two equally-broken couriers unrankable against each other. And three weights is
three numbers nobody will ever set correctly.

Everything is now **expected cost in paise**:

```
expected = fee + P(fail) × FAILURE_COST + eta_minutes × LATENESS_PER_MINUTE
```

One unit, no weights, and the two constants are questions a restaurant can
answer: what does a failed delivery cost, and what is a minute of waiting worth.
`test_adding_a_candidate_never_reorders_the_others` keeps it absolute.

**A prior cannot carry a cold start.** `PRIOR = 8/10` was meant to put a
brand-new courier at ≈0.8 reliability. It puts it at **0.49** — because Wilson is
*supposed* to be unconfident with ten observations — and no tuning fixes it: a
prior big enough to give 0.8 (≈71/80) also drowns real evidence, so a courier
that lost half of its next twenty deliveries still scored 0.72.

"What we know" and "what we do about not knowing" are two questions and one
number cannot answer both. The prior stays small and honest; the cold start is
an explicit rule above it — below `MIN_SAMPLE` bookings a courier is
`UNPROVEN_P_FAIL` and ranked on price and proximity alone, which is the correct
thing to do about a courier nobody has evidence on. Without it a new provider
scores badly for having no record, is never chosen, and therefore never earns
one: **a lockout that looks exactly like a reasoned decision.**

`UNPROVEN_P_FAIL = 0.20` is pinned by monotonicity — at 25 bookings a perfect
record scores 0.186 and two losses score 0.260, so an unknown sits between them
and a courier is never punished for *having* a record.

### What "optimized" comes down to

Three filters, cheapest first, and each is a test:

| | costs |
|---|---|
| disabled account, or open circuit | no network call |
| `covers()` says no | no network call |
| `quote()` misses the budget | scored unavailable, **does not delay the order** |

The deadline is the one that matters. A fan-out is only as fast as its slowest
member unless something stops waiting, and a diner is waiting inside a WhatsApp
turn — so `asyncio.gather` with a per-courier `wait_for`, and total latency is
the budget rather than the sum.

**The circuit breaker lives in the database, not in process memory.** There are
several replicas; an in-process breaker is one each worker learns separately, so
a courier that is down gets rediscovered once per process per cooling window.

**Coverage is three-state.** `app/chat/address.py:too_far` deliberately answers
"deliverable" when coordinates are missing, so "we have not geocoded you yet"
never becomes "we do not deliver to you". For coverage that degradation is
backwards — an ungeocoded address cannot be quoted by anyone — so `covers()`
returns `yes` / `no` / **`unquotable`**, and the third takes the flat-fee path
rather than a fan-out guaranteed to come back empty, slowly.

### Two more bugs the tests caught

**A duplicate index name.** `index=True` on `deliveries.status` auto-generates
`ix_deliveries_status`, which is the name the composite `(status, created_at)`
index already used. SQLite refused it at create time; the composite covers
status-only lookups on its leftmost column anyway.

**`circuit_open` broke on SQLite.** Postgres returns an aware datetime for a
`timestamptz`, SQLite returns a naive one, and comparing them raises
`TypeError` — so the breaker would have worked in production and exploded in
tests. `app/catalog/syncer.py` coerces for the same reason.

| What | Where |
|---|---|
| The seam | `backend/app/delivery/base.py` |
| Registry + breaker | `app/delivery/registry.py` |
| Scoring (pure) | `app/delivery/router.py`, `reliability.py` |
| Fan-out + deadline | `app/delivery/dispatch.py` |
| A courier for tests | `app/delivery/fake.py` |
| Models | `app/models/delivery.py`; migration `a3e17f4c82b9` (round-tripped) |
| Tests | `tests/delivery/test_router.py` (18), `test_dispatch.py` (14) |

Suite: 1811 passed, 21 skipped.

**Next.** Phase B is the real Uber Direct client — cached OAuth (their token
lasts 30 days and their docs warn against per-call fetching), the webhook, and
the dispatcher loop. Phase C is the money: quoting at checkout and
`calculate_totals(delivery_paise_override=…)`.

---

## 50. Uber Direct, and the mistake that would never have shown up (2026-08-30)

Phase B of §49. The router had nobody to route to; now it has Uber Direct, a
loop that books, a callback that reports back, and a poll for when the callback
does not arrive. A delivery is bookable end to end.

**The bug this phase was really about.** Uber's access token is valid for
**thirty days**, and their authentication guide says it "should be cached and
re-used across requests until (or shortly before) expiration". Fetching one per
call is the obvious mistake because the OAuth exchange *looks* like part of the
request — and it would have worked. Every response correct, every order
dispatched, every test green, and every quote paying for a second round trip
forever. `test_the_token_is_fetched_once_and_reused` counts the auth calls,
because counting them is the only way anything would ever have noticed.

The cache lives in `courier_accounts.credentials_encrypted`, not in process
memory, for the same reason the circuit breaker does: **an in-process cache is
one every replica fills separately.** But `app/delivery/uber.py` may not touch
the database — no provider may (`app/onboarding/provider.py:9-13`) — so it
mutates its own *copy* of the credentials and raises `credentials_changed`;
`registry.persist_credentials` writes it back encrypted. Without that call the
token is refetched every time, invisibly. It is commented as such in three
places, which is two more than usual and still probably right.

**A permanent error means two different things, and only one is a fault.**
`quote()` treats a permanent `CourierError` — Uber refusing an address — as a
**decline**, returning `None`. Counting it as a failure would open a circuit
over one bad postcode and retire a working courier. A 5xx or a timeout is still
a fault and still feeds the breaker. The same split as `app/channels/meta.py`,
applied to a different question.

**The dispatch hook fires on the transition, not the call, and not on
`preparing`.** `_ALLOWED` permits forward skips, so a small kitchen tapping
straight to `out_for_delivery` is a real transition — hooking `preparing` alone
would have dispatched nothing for exactly those restaurants, and it would have
read as "the router doesn't work sometimes". The trigger is **the first
transition out of `new` that is not a cancellation**, and because `set_status`
returns early when the status is unchanged, a double-tapped accept books once.

Booking is **not** in that transaction. `set_status` runs synchronously behind
the console's accept button; an inline Uber call would put a third party's
latency there and could fail *after* the diner has been told the kitchen is
cooking. The transaction writes a `deliveries` row at `pending` beside the
status change and the event, and `DeliveryDispatcher` — the sixth background
loop of the established shape, advisory-lock namespace `0x4E4B5302`, first to
stop because it now writes orders too — books it.

**Two cheap guards keep the platform quiet.** `set_status` writes no dispatch
row for an order with no address (two of the three placement paths never
collect one) and none for a restaurant with no enabled courier account — which
is *every* restaurant today. Without the second, each of them would accumulate
a failed delivery per order for a router nobody switched on.

**Idempotency is by rank, not by a seen-set.** The callback acks first and
processes after, which is the only way to survive a provider that retries
anything slower than a fast 200 — so a redelivered callback is the normal case.
`app/delivery/status.py` answers it from the row's own status: anything not
further along changes nothing, and nothing follows a terminal state. Three
`delivered` callbacks, one delivery in the books.

**What a courier is allowed to change.** Pickup advances the order to
`out_for_delivery` — the food is demonstrably on a bike, and that is what the
word means — through `set_status`, never a direct write. `delivered` does
**not** complete the order: `COUNTED` (`app/models/order.py:72`) derives
revenue, order counts and popularity from `OrderStatus`, so a third party
saying "dropped off" must not close a restaurant's revenue line, and there is
no settlement behind it either. A cancelled *delivery* never cancels the
*order*: `app/orders/sla.py:39-41` — food mid-cook is flagged and never
touched, and cancelling would make `notify.py` tell the diner "You haven't been
charged" about a meal that exists.

**The reconciler is what makes the webhook allowed to be best-effort.** Live
deliveries quiet for five minutes get one `track()` call, applied through the
same path a callback uses. Without it a dropped webhook strands an order at
`booked` forever and nothing ever notices — the reasoning `OnboardingReconciler`
was built on, and it bites harder here.

**The tracking link goes to the console, not the diner.**
`app/messaging/notifier.py:15-16` never attempts a message outside Meta's
24-hour customer-service window, and a courier is assigned hours after a diner
last typed anything — so a free-form "here's your driver" is undeliverable by
design. It needs an approved template, which is a Meta review cycle. The
restaurant reads it out; `CourierRow` on the orders board shows the status, the
driver, the phone number and, when a dispatch fails, the reason in red.

**Verified.** 1864 passing (74 delivery, of which 16 pin Uber's wire format
against `httpx.MockTransport` and 14 the callback's auth and idempotency; 11
pin the `set_status` hook). Frontend typechecks.

**Not done.** `DELIVERY_CALLBACK_TOKEN`, `UBER_WEBHOOK_SECRET` and the
per-restaurant Uber credentials are all unset, so nothing dispatches yet — no
`courier_accounts` row exists on any of the 15 restaurants. There is no console
UI for connecting a courier account; credentials go in by hand for now.

**Next.** Phase C is the money: quoting at checkout on the address-bearing
path, `calculate_totals(delivery_paise_override=…)`, and the confirm-only-when-
higher rule. It lands last on purpose — it is the only part that changes what a
diner is billed, and it should land on a router already known to work.

---

## 51. The money: quoting at checkout, and the one time it interrupts you (2026-08-30)

Phase C of §49, and the last of it. A courier now prices the journey before the
order exists, and the diner is billed what the courier said.

**The rule, and it is deliberately asymmetric.** A diner is never billed more
than the number they last saw without saying yes to it. Billed *less* needs no
permission — interrupting somebody to tell them they are paying less is worse
service, not better. So:

    no quote            flat fee, order placed, diner never re-asked
    quoted ≤ shown      the quote, silently
    quoted > shown      one confirmation, then the quote

That does mean that when quotes land below `delivery_fee_paise`, the flat fee
the cart showed was never real. That is a pricing decision surfacing, not a
routing one, and charging the higher of the two to avoid admitting it would be
the actually dishonest option.

**`calculate_totals` is still the only place a bill is produced.** It gained
`delivery_paise_override`, and §5's "no method accepts a price argument" is
intact: the rule is about numbers a *caller* could invent, and this one is a
courier's quote that `app/delivery/pricing.py` fetched and nothing in the
conversation could influence. One caller passes it. Every test on this path
asserts `total == subtotal + tax + fee` on the order row rather than trusting
the sentence.

**No quote columns on `carts`, and that was the first design.** A quote is a
third party's non-deterministic number with a TTL keyed on (address, time); a
cart is keyed on (restaurant, diner). Storing one on the other makes the cart
summary, `place_order` and the diner API each return a different total
depending on when the quote last ran, and a diner who changed address keeps a
stale fee. Passed as a parameter, it exists only for the call that has a reason
to know it.

**Quoting is asked once, at checkout, and never on a cart view.** A cart is
looked at far more often than it is ordered, and a quote is a billable call.

**Where the confirmation lives.** `diner_sessions.pending_quote` — a column,
not a table, for `pending_flow`'s reason two lines above it: the lifetime is one
exchange, so a table would be one that needs sweeping. It carries the address as
well as the number, because a diner who unticked "save this address" has an
object with **no row behind it** (`id is None`), and an id alone would lose
their address between the question and the answer. A saved id is still re-read
through `AddressBook.get`, which scopes by restaurant and diner — the button
itself (`addr:fee_ok`) carries nothing a client could alter.

The two new ids sit under the `addr:` prefix, so `is_address_action` already
routes them and no webhook learns a fourth button family. The address stage is
left *set* while the question is on screen, so "somewhere else" works typed as
well as tapped.

**A stale quote is re-quoted, not billed.** Couriers price against live supply.
A fee accepted an hour later is a different fee, and charging the old one
because it happened to be the one we asked about is the quiet version of the
thing the confirmation exists to prevent. Held fifteen minutes; past that,
`place` runs again with no override and asks again if the answer is again
higher.

**A correction to §50.** `deliveries.quoted_fee_paise` was being written with
the *booking-time* quote, which made the variance against `booked_fee_paise`
zero by construction — the one thing those two columns exist to measure. It now
records `orders.delivery_paise`: what the diner was actually shown, which is
what the model docstring said all along.

**Still two of three placement paths, unchanged and named as such.**
`app/catalog/intake.py` and `POST /api/diner/order` both call
`place_order(restaurant_id, diner_wa_id)` with no address. A diner who was never
asked where they live cannot be quoted, so those keep the flat fee. That is the
honest v1 answer, not an oversight.

**Verified.** 1881 passing (17 new), including: quoting failing soft on a
courier that raises; an ungeocoded address taking the flat-fee path rather than
passing the coverage filter; a cheaper quote applied silently; a dearer one
placing nothing until confirmed; a double-tapped confirmation producing one
order; an unsaved address surviving the round trip; and a forged
`address_id` in the held quote reaching nobody's home.

**Not done, and unchanged from §50.** No courier account exists on any
restaurant and `DELIVERY_CALLBACK_TOKEN` is unset, so every order today takes
the flat-fee path after one indexed query and no network. There is still no
console UI for connecting a courier. And the standing caveat from §49: **there
is no payment system in this codebase** — "billed" means the number on the bill
the diner settles at the door, and fee variance between the quote shown and
what Uber invoices has no settlement path. That is worth deciding before this
feature earns its keep.

---

## 52. Uber Direct, connected — and the bug the connection found (2026-08-30)

Real credentials went into the router today (NOKVO AI LLP's Test App), and
probing them before trusting them found a defect that all 1,881 tests had been
passing over.

**⚠️ UBER'S DURATIONS ARE MINUTES, NOT SECONDS.** `app/delivery/uber.py`
divided every duration by 60, on an assumption about the wire format that no
real response was ever checked against. A live quote settles it:

    "created":     "2026-08-30T07:33:29Z"
    "duration":    94
    "dropoff_eta": "2026-08-30T09:07:44Z"

`created` + 94 **minutes** is `dropoff_eta`, to the second. `pickup_duration:
25` is 25 minutes to reach the kitchen — no courier has ever reached a kitchen
in 25 seconds.

**Why it would never have surfaced.** Every ETA came out sixty times too small,
and nothing failed. `router.py` scores
`eta_minutes × lateness_paise_per_minute`, so 25 minutes to the kitchen
contributed ₹1 instead of ₹75 — and **driver proximity, one of the four signals
this router was built to weigh, quietly stopped counting.** Ranking silently
collapsed to fee and reliability. The diner was separately told "about 2
minutes to you" about a 94-minute delivery.

The test that covered this asserted the wrong thing confidently
(`test_seconds_become_minutes`, 660s → 11 min) because its fixture was
*invented from the same assumption as the code*. A test written from a guess
tests the guess. The fixture is now a payload captured from the live API, and
a second test recomputes the unit from `created`/`dropoff_eta` rather than
restating it — so the docstring alone cannot justify re-introducing the divide.

**A second, smaller one:** `CheckoutQuote.minutes` added `pickup_eta_minutes`
to `dropoff_eta_minutes`. Uber's `duration` is measured from the quote and
already contains the pickup leg, so that double-counted it — 119 minutes quoted
for a 94-minute delivery.

**What is connected.** `harish` (id 97, Deccan Dum) has an enabled
`uber_direct` account, Fernet-encrypted, with the cached 30-day token persisted
on first use — verified: the probe reported "cached OAuth token refreshed and
stored", which is `registry.persist_credentials` doing the job §50 said was
invisible if it did not.

It needed two other fixes to be quotable at all. The restaurant had **no
coordinates**, so `covers()` returned `unquotable` for every address and the
courier would never have been asked — indistinguishable from "the router
doesn't work". And `delivery_area` was null, which `pickup_from()` falls back
from to the bare name: a courier cannot send a driver to "Deccan Dum". Both are
now Banjara Hills, Road No 12.

**Coverage is 3 km**, chosen deliberately and tight. Measured live:

    Jubilee Hills   ~2.4 km   coverage yes   ₹172.29   30 min to kitchen, 91 to door
    Hitec City      ~6.5 km   coverage NO    (₹197.31 had we asked)

So the radius is currently declining journeys Uber would take. `app.couriers
probe` prints the would-be quote even when coverage says no, because tuning a
radius without that number is guessing.

**New: `python -m app.couriers`** — `list` / `attach` / `enable` / `disable` /
`probe`, the `app/promote.py` trust boundary applied to credentials. Secrets are
read from the environment, never argv, for the reason `promote.py` gives about
passwords: an argument is in `~/.zsh_history` and in `ps` output. `attach` does
not enable unless told to, and `list` reports which credential keys exist
without printing one. There is still no console UI for this.

**Live for the diner? Not yet, and one thing is deliberately not done.**
`DELIVERY_CALLBACK_TOKEN` is now set, so the webhook endpoint is authenticated
and live — but `PUBLIC_BASE_URL` is unset and the callback is not registered
with Uber, so status updates arrive only through the dispatcher's five-minute
`track()` poll. That is the reconciler doing exactly what §50 built it for: a
webhook that never arrives must not strand an order.

Register this once a tunnel is up, then set `UBER_WEBHOOK_SECRET` from Uber's
dashboard:

    <PUBLIC_BASE_URL>/api/webhooks/delivery/uber_direct/<DELIVERY_CALLBACK_TOKEN>

**One thing to decide.** Restaurant 97's `delivery_fee_paise` is **0**, and Uber
quotes ~₹172. Under §51's rule every order will therefore stop and ask "delivery
is ₹172, not the ₹0 shown" before placing — correct behaviour, poor reading. A
flat fee near the real quote would make the confirmation the exception it was
designed to be rather than the rule.

---

## 53. The end-to-end test, and the four bugs it found (2026-08-30)

One simulated delivery, booked against the live Uber Direct API through the
real code path — cart, address, checkout quote, fee confirmation, console
accept, dispatcher, reconciler. It worked on the fifth attempt. The four
failures in between are the point of this entry, because **all 1,881 tests
passed while every one of them was present**, and each would have failed
silently in production rather than loudly.

### 1. Durations were read as seconds (§52)

Already recorded. Ranking lost driver proximity entirely.

### 2. `book()` sent a `quote_id` and nothing else

Uber's answer, in full:

    {"pickup_address": "This field is required.",
     "pickup_name": …, "pickup_phone_number": …,
     "dropoff_address": …, "dropoff_name": …, "dropoff_phone_number": …,
     "manifest": "Please provide at least one manifest item description"}

**Every booking would have failed.** The test asserting the two-key body was
"correct" passed because the mock returned 200 for any request — a mock that
accepts anything tests nothing. `Quote` now carries the pickup and dropoff it
was made for, `book()` takes the order's real lines as a manifest, and **the
mock now returns Uber's own 400 for an incomplete create.**

### 3. Phone numbers went out raw — and failed *invisibly*

    {"dropoff_phone_number": "dropoff phone number is not valid."}

`diner_wa_id` is `919876543210` with no `+`; `whatsapp_phone` on restaurant 97
was a bare ten digits. Uber wants E.164.

⚠️ **This is the worst of the four, because of how it failed.** A 400 is
permanent, `quote()` deliberately treats a permanent error as a *decline*, so
it returned `None`, the router reported "no courier available", and checkout
fell back to the flat fee. No error, no log line above INFO, no failed order —
**every quote on the platform would have returned nothing and nobody would ever
have known why.** The decline-not-fault rule is still right (§50: an address
problem must not open a circuit); it just means a malformed request is
indistinguishable from a busy city.

The fix is a boundary conversion over `app/identity/phone.py:to_e164` — "the
one place a phone number becomes canonical" — not a second normaliser. That
file exists *because* `917569672503` and `7569672503` once meant two different
restaurants; writing new digit rules in `uber.py` would have been the same bug
from the other side.

### 4. Create needs the coordinates again, or it refuses

    {"param_details": "delivery location changed"}

Uber geocodes the address strings afresh on create and rejects the delivery
when the result drifts from the quote. Measured directly:

    strings + quote_id            400  "delivery location changed"
    strings + coords + quote_id   201  fee 17229 — the quoted price
    strings, no quote_id          201  fee 16798 — a DIFFERENT price

The third is the trap. Dropping `quote_id` also "works" and silently re-prices,
billing the diner ₹167.98 against the ₹172.29 they agreed to — precisely what
`render.confirm_higher_delivery` exists to prevent. The coordinates are sent.

### What the working run proved

    quote ₹172.29 > ₹0 shown   ->  confirmation asked, nothing ordered
    confirmed                  ->  order at delivery=17229, total=62229
                                   (subtotal + tax + fee, arithmetic checked)
    console accept             ->  deliveries row at `pending`
    dispatcher                 ->  booked del_K6qTQOUSQ3qafVlnFfWmqQ
                                   quoted 17229 == booked 17229, variance 0
    reconciler poll            ->  booked -> assigned (courier "Alex H.")
                                   -> picked_up -> delivered

And the two rules that matter held: **pickup advanced the order to
`out_for_delivery`**, and **`delivered` did not complete it** — the order
finished at `out_for_delivery`, because a courier does not write a restaurant's
books. `courier_stats` recorded booked=1, delivered=1, avg pickup ETA 30.0 min.
The decision reads as a sentence: *"uber_direct: ₹172.29 fee + 20% risk (₹40) +
30 min to pickup (₹90) = ₹302.29"* — and that ₹90 lateness term is the one bug
#1 had been zeroing.

**The whole lifecycle ran on the reconciler poll**, with no webhook registered.
That is §50's backstop doing exactly its job, and it is now demonstrated rather
than argued.

### Test mode is a property of the account

`credentials.test_mode` adds Uber's `test_specifications.robo_courier_specification`,
so the lifecycle is simulated and no human is dispatched. **Per account, not per
deployment**, so a row is self-describing — nobody should have to work out later
whether restaurant 97's August deliveries were real. The tracking URLs confirm
it: `tenancyOverride=uber/testing/direct/…`.

### The lesson, stated plainly

Three of these four bugs were *encoded in their own tests*, because the fixtures
were invented from the same assumptions as the code. A test written from a guess
tests the guess. Every Uber fixture is now a captured live payload, and the mock
enforces Uber's validation rather than accepting whatever it is sent.

**Cleaned up.** The test order, its delivery, notifications, outbox rows,
counters, address and the temporary menu item are removed; restaurant 97 is
back to 0 orders and 0 menu items. Two probe deliveries were cancelled through
`courier.cancel()`, which also verified that method against the live API.

**Verified.** 1,885 passing (24 delivery-client tests), frontend typechecks.

---

## 54. Pidge, and an aggregator inside the aggregator (2026-08-30)

Second courier. §49 predicted this would be "a second file", and it very nearly
was: `app/delivery/pidge.py`, one enum member, one registry branch. **No
migration** — `Enum(native_enum=False)` emits a plain VARCHAR in SQLAlchemy 2.0
with no CHECK constraint, verified against the live database rather than
assumed.

**Pidge is itself an aggregator.** One quote prices porter, wefast and
shadowfax side by side, and Pidge allocates between them. So the router now
ranks Pidge's best offer against Uber's, and one integration bought three
networks.

### The contract was measured, not remembered

There is no public API reference — the help centre documents token generation
and nothing else. Every endpoint below was found by sending a deliberately
incomplete body and reading Pidge's own validation back, which is §53's lesson
applied *before* shipping rather than after:

    POST /v1.0/store/channel/vendor/login      {username, password} -> {data:{token}}
    POST /v1.0/store/channel/vendor/quote      {pickup:{coordinates:{latitude,longitude}},
                                                drop:[{ref, location:{coordinates:{…}}}]}
    POST /v1.0/store/channel/vendor/order      {sender_detail, poc_detail, trips[]}
    GET  /v1.0/store/channel/vendor/order/{id} status
    PUT  /v1.0/store/channel/vendor/order/{id} cancel — EMPTY body, every field "not allowed"

### Four traps, all measured

**⚠️ The token already contains `Bearer `.** Login returns `"Bearer c3Rrb…"`,
so the header is the token verbatim. Adding the usual prefix produces
`Bearer Bearer …` — and because the auth middleware runs *before* routing, every
path 401s, including ones that do not exist. The symptom reads as "the entire
API is broken", not as a header problem.

**⚠️ `price` is RUPEES, as a float** — `114.63`, and literally
`116.24000000000001`. README §5 says money is integer paise and no float touches
it; this is where that rule earns its keep, because `int(1.15 * 100)` is 114.
The conversion goes through `Decimal`.

**⚠️ Unserviceable comes back as HTTP 200 with `price: 0`.** Hyderabad to Delhi
— 1,538 km — quotes wefast at zero rupees with `pickup_now: false`. Booking it
would dispatch an interstate delivery for free and look, in every log line,
like the router finding a very good deal. A zero price is a refusal.

**⚠️ `/serviceability` cannot say no.** It answered `{"serviceable": true}` for
that same Hyderabad-to-Delhi journey. A check that only ever agrees is not a
check, so `covers()` uses the account's own radius, as Uber's does.

### The bug the live fan-out found

With both couriers enabled, the first real run scored:

    pidge        ₹107.37 fee + 20% risk (₹40) + 0 min to pickup (₹0)  = ₹147.37
    uber_direct  ₹172.29 fee + 20% risk (₹40) + 25 min to pickup (₹75) = ₹287.29

**Pidge's shadowfax network reports a null `pickup_min`, and it was being
flattened to zero** — so the courier that said nothing was scored as if a driver
were already at the door, while Uber was charged ₹75 for answering honestly.
The unknown was the winning move.

`Quote.pickup_eta_minutes` is now `float | None`, and `router.py` substitutes
`UNKNOWN_PICKUP_MINUTES = 20.0` — the same principle as
`reliability.UNPROVEN_P_FAIL`, which already refuses to treat a courier with no
history as perfect. After the fix:

    pidge        ₹107.37 fee + 20% risk (₹40) + 20 min to pickup (₹60) = ₹207.37
    uber_direct  ₹172.29 fee + 20% risk (₹40) + 25 min to pickup (₹75) = ₹287.29

Pidge still wins — but on being ₹65 cheaper, not on being evasive. Whole
fan-out: **0.79s**, two live providers, inside the 2s budget.

### What the seam had to grow

`Address` gained `city`, `state` and `postal`. Uber geocodes a line and wants
coordinates; **Pidge's create-order refuses without all three spelled out**, and
a seam carrying only a line and a point would have made the second provider
unbookable. `postable` is the predicate, and a dropoff without it reports
`unquotable` — said at *coverage* time, so the order quietly takes another
courier rather than being quoted, ranked, won, and then failing with the food
already cooking.

`restaurants` has no city/state/pincode column, so the kitchen's live beside the
radius on the courier account (`--city/--state/--pincode`). Pidge's requirement
is not a fact about restaurants, and inventing three columns for one provider is
how a seam stops being one.

### Known limitations, stated rather than discovered later

* **Pidge mints no quote handle.** `/order` prices itself at creation, so
  nothing binds the quoted price the way Uber's `quote_id` does. The gap shows
  up as `quoted_fee_paise` against `booked_fee_paise` rather than being hidden.
* **`pickup_ready_at` is not sent** — `/quote` takes two points and has no
  scheduling field. Pidge prices for now; Uber prices for when the food is
  ready, which is strictly better.
* **`drop_min` is unusable** (it returned `-0.0166`), so no dropoff ETA.

### ⚠️ Not tested end to end, deliberately

Quote, coverage, auth, token caching and the two-courier fan-out are all
verified **live**. `book`, `track` and `cancel` are implemented from the
measured contract and covered by unit tests, but **no live Pidge order was
created**: unlike Uber's robo courier there is no sandbox mode, so a real
`POST /order` dispatches an actual rider in Hyderabad at ~₹107. That is a
decision to take deliberately, not one to discover in a README.

**Verified.** 1,901 passing (16 new Pidge tests, every fixture a captured live
response). Both couriers attached and enabled on `harish`.

## 55. Shadowfax, and a courier that will not quote you (2026-08-30)

Third courier, and the first one that does not fit the shape the other two
established. `app/delivery/shadowfax.py`, one enum member, one registry branch,
one webhook reader. **No migration** — the same `Enum(native_enum=False)`
property §54 records, re-verified against the live database: all three
`provider` columns are plain `varchar(32)` with **zero** CHECK constraints.

### ⚠️ The central fact: there is no quote endpoint

Uber has `/delivery_quotes`. Pidge has `/quote`. Shadowfax has neither, and this
is not a gap in the research — the whole published blueprint was pulled and
read (`jsapi.apiary.io/apis/sfxmarketplace.apib`, 113 KB), and there is no route
anywhere that returns a delivery price or a rider ETA:

    /v1/serviceability/                  pincode pair -> yes/no. No price.
    /v3/clients/orders/                  create. Prices nothing, returns an AWB.
    /v4/clients/orders/{awb}/track/      status history. No fee.
    /v1/clients/order_update/            edit customer details.

Shadowfax hyperlocal merchants are on a **negotiated rate card**, agreed once
with an account manager and not queried per order. So that is what is modelled:
the card lives on the courier account and `quote()` reads it.

**This is not a fabricated price, and the distinction is the whole design.**
Inventing a plausible fee would be §53's mistake with money attached — the
router would rank a number nobody agreed to, and `booked_fee_paise` would
diverge from `quoted_fee_paise` on every order with no explanation. A rate card
is the merchant's *real* contracted price. With none configured this courier
**declines**, the same fail-closed rule an unset credential follows.

Two consequences, both good:

* **`quote()` makes no network call at all.** It cannot miss the 2.0s fan-out
  deadline, cannot time out, and cannot open a circuit. Asserted by a test whose
  mock transport fails the test if it is ever reached.
* **`pickup_eta_minutes` is `None`, honestly** — and this is the same network
  that caused the bug `UNKNOWN_PICKUP_MINUTES` exists for. Through Pidge,
  shadowfax returns a null `pickup_min`; flattened to 0 it scored ₹0 of lateness
  against Uber's honest 25 minutes and won a live fan-out **on silence**. Direct
  Shadowfax is now priced by that same pessimistic default, which is the only
  defensible way to rank the same rider twice.

### We could already reach Shadowfax — through Pidge

§54: one Pidge quote prices porter, wefast and shadowfax together. So the router
can now find itself ranking `shadowfax` against `pidge` *whose winning network
is also shadowfax*. **That is not a duplicate to collapse.** They are two
commercial paths to the same rider at different prices, and picking the cheaper
is the entire job. The `decision` JSON records the Pidge side's `network`, so
which one won stays answerable.

What direct integration buys is margin (no aggregator markup), not reach.

### The traps

**⚠️ `Token`, not `Bearer`** — the Pidge trap mirrored. The blueprint is
explicit: "The `Authorization` value itself contains the Word 'Token'".

**⚠️ `rts_details` is the RESTAURANT.** "Return to seller" is an e-commerce
idea — where an undelivered parcel goes — and for food that is back to the
kitchen. The field names invite the diner's address, and sending it would tell
Shadowfax to return a failed delivery to the person who never received it.

**⚠️ `product_value` is RUPEES**; we hold paise. Converted at the boundary
through `Decimal`, like every other money crossing.

**⚠️ I shipped `cancel()` as `return False` and it was wrong.**
`/v3/clients/orders/cancel/` is real — it is in the **unified** blueprint, and I
had only read the marketplace one. What made the mistake stick was that the
marketplace API's `order_update` *looks* like a cancel and lies (below), so
finding the lie felt like confirmation instead of an unchecked assumption. Two
traps inside the real one, both measured:

* **`responseCode` is in the BODY and disagrees with the HTTP status.** A 200
  carries `304` — *queued*, the shipment is moving and will be stopped at the
  next facility, which IS a cancellation. A 400 carries `500` — transient.
  Reading `response.status_code` gets both backwards, and the queued case
  backwards means the dispatcher books a second courier for food nobody is
  carrying.
* **A just-booked order answers `400 "Order is being processed. Please try
  cancelling after sometime"`** — in no blueprint, found by cancelling seconds
  after booking. It reads exactly like "too late", and `False` means "already
  delivered, nothing to undo". The same AWB cancels cleanly on retry, so this
  is a retryable error, not a no.

Cancelling twice is safe and idempotent, and `request_id` takes either the AWB
or our own `client_order_id`. Verified live end to end.

**⚠️ The push callback keys on `awb_number`, not `order_id`.** `order_id` is the
value *we* sent — our own order code, echoed back — so matching on it would look
like it worked while resolving against the wrong column.

**⚠️ The rate card is written against ROAD distance; `distance_km` is
haversine.** Measured in Hyderabad this session, road ran ≈1.4× straight-line, so
a card copied off a contract and applied to straight-line kilometres under-prices
every delivery by about that factor. `road_factor` makes the correction a stated
number on the account rather than a discrepancy someone finds in the invoice.

### Then the token arrived, and five things were wrong

A staging token landed the same day, and going to the live API changed five
things. §53's lesson arriving on schedule: the blueprint is not the API.

**⚠️ Every validation failure is HTTP 200.** Not 400, which is what the
blueprint implies. Measured on staging:

    no rts_details       200  {"message":"Failure","errors":"Return details are Required"}
    no product_details   200  {"message":"Failure","errors":"Product details is Required"}
    no pincode           200  {"message":"Failure","errors":"Customer Pincode is Required"}
    bad phone            200  {"message":"Failure","errors":["Invalid Customer contact number"]}
    dead pincode         200  {"message":"Failure","errors":"…Pincode 500033 is not serviceble"}

A client that trusted the status code would treat every one of those as a
successful booking and hand the diner a delivery that does not exist. The
`errors` check on a 200 was already there — reasoned from the blueprint showing
the field — and this is what it was for. Note it is a bare **string** in four
cases and a **list** in the fifth.

**⚠️ `order_update` looks like a cancel and lies.** This is the sharpest finding.
On a real order sitting at `new`:

    status="cancelled_by_customer"  ->  200 {"message":"Request accepted."}
    status="cancelled"              ->  200 {"message":"Request accepted."}
    status="banana"                 ->  200 {"message":"Request accepted."}
    status=""                       ->  200 {"message":"Request accepted."}

The order's status after all four: **`new`**. It is not validating the
vocabulary at all. And it is convincing precisely because it *does* validate two
other things — an unknown AWB is refused with "Invalid Order", and the
documented `rts`/`rto` transition is refused with a real explanation. So an
implementation that posted `cancelled_by_customer` and returned `True` on 200
would report **every** cancellation as successful while the rider kept riding,
and would pass any test written against the status code. `cancel()` returning
False was reasoned from the docs; it is now measured, for a better reason.

**⚠️ A repeated `client_order_id` is refused — and this was a real bug.**

    Order for COID : NDDUPTEST01 is already created with AWB : SF1811301303OKP

Good news and a trap together. Shadowfax will not double-dispatch. But the
create is not idempotent from *our* side: if the first request succeeded and its
response was lost — a timeout, a redeploy mid-flight — the dispatcher retries,
gets a **permanent** error, and abandons a delivery a rider is genuinely coming
for. `book()` now recovers the AWB from the refusal text and adopts the existing
order, putting the contracted fee back (`track()` reports none). Verified live.

**⚠️ `rider_name` and `rider_contact` exist, and no blueprint documents them.**
They are in the live v4 track response, null until a rider is allocated. Reading
the documentation alone would have concluded this provider never names its
courier — and the console would have shown a restaurant an empty "who is coming"
for the life of the integration.

**⚠️ `/v1/serviceability/` is pincode-level, not hyperlocal.** Bengaluru 560007
to Delhi 110009 answers `serviceability: true`. Same shape as Pidge's, and the
same conclusion: it cannot be a distance filter, so `covers()` uses the
account's radius. It does report the two legs separately, which is genuinely
useful. Hyderabad 500034 is not serviceable on staging at all.

Also: create fails at 200 while a bad AWB on **track** really is a 400. The two
are not consistent, so both paths are handled.

### Verified live, and what is not

Against staging (`dale.staging.shadowfax.in`) on the NOKVO AI LLP account:
auth (`Token` accepted; `Bearer`, bare and absent all 401), serviceability,
**a real order created** — `SF10000001OKP` — tracking, the duplicate-create
recovery, and the unserviceable refusal. The `attach` → `probe` CLI path runs
end to end.

**Not verified: the lifecycle past `new`.** Staging allocates no rider, so
`assigned` → `picked` → `delivered` and the push callback have never been seen
move. The status map is from the blueprint's own table and is unproven in
motion.

**⚠️ The token is STAGING ONLY** — production returns 401 for it — and the
account is attached to `harish` **disabled**. It must stay that way: a staging
token on a live restaurant books orders into a sandbox that no rider ever sees.

### ⚠️ This token is the WRONG SHADOWFAX PRODUCT

The rate card was my inference, and it was challenged: *"there is no standard
price for delivery, the delivery price is calculated by the provider."* Correct
in principle — Uber and Pidge both do — so it was worth settling empirically.

**Every money field in both blueprints is about the goods**: `product_value`,
`cod_amount`, per-SKU `price`, GST on the invoice. There is no delivery-fee
field anywhere, in any request or response, on either API. No pricing endpoint
responds either — ~22 path variants across `dale.staging` and `api.shadowfax.in`,
both methods; `hlapi` / `hyperlocal` / `ondemand` do not resolve.

The conclusion is not "Shadowfax has no pricing". It is that **this token opens
Shadowfax's e-commerce product, not their hyperlocal one.** Everything on it is
AWB-shaped freight: `rts_details`, warehouse models, GST invoicing,
`promised_delivery_date`, `order_service: ndd`. That product is billed on a
contracted rate card per shipment, which is exactly why it has no quote. The
hyperlocal on-demand API — the one with a live fee and a rider ETA — is a
separate product, obtained from the account manager.

**So the rate card has been REMOVED from the account**, deliberately. A made-up
₹45/3 km/₹9 priced Banjara Hills → Jubilee Hills at ₹50.76 against Pidge's ₹107
and Uber's ₹172 — it would have won *every* fan-out at a price Shadowfax never
agreed to. With no card the courier declines cleanly and says why, which is the
same fail-closed rule an unset credential follows. `probe` now prints
`declined — no quote for that journey`.

### The hyperlocal API exists — and it does not quote either

"Is there no hyperlocal API, or is this one used for both?" Both halves checked,
and the answer is neither.

**It is not one API for both.** The e-commerce API validates `order_service`
against a closed vocabulary and gives two *different* errors: `ndd` and
`surface` fail on coverage ("Pincode 560077 is not serviceble" — so it knows
them), while `hyperlocal`, `express` and `instant` fail with **"Invalid order
service"**. It does not know the word. The account's own service list confirms
it — `customer_delivery` and `seller_pickup` only, whose tiers across 600
pincodes are Regular, Surface, Large, Marketplace, Large_Mkt, Surface_Mkt,
Connect_Mkt. All freight. No hyperlocal tier anywhere.

**And a separate hyperlocal API does exist**, found at `sfxapi.docs.apiary.io` —
the *Shadowfax Order Management API*, "our on-demand hyper-local delivery
platform". Different host, different paths, different token:

    POST /v1/stores/orders/                        create
    PUT  /v1/stores/orders/{sfx_order_id}/status/  cancel, with reasons
    GET  /v1/stores/orders/{id}/status/?rider_info=true

It is unmistakably built for food: `store_code`, `preparation_time` in minutes,
`scheduled_time` (blank for instant pickup), a per-order `callback_url`, and
`rider_details` carrying the rider's name, phone and **live location**. Webhook
events are `ALLOTTED` (rider_name, rider_contact) → `DISPATCHED` (dispatch_time,
a `track` URL) → `DELIVERED` / `CANCELLED`.

`api.shadowfax.in/api/v1/stores/orders/` is live and answers our token with
`{"message":"Invalid token."}` — note that is a DIFFERENT error from the
e-commerce API's "Authentication credentials not provided", which is how we know
the endpoint is real and merely closed to us. (`hobbit.staging` no longer
resolves.)

**⚠️ But the hyperlocal API has no quote endpoint and no fee field either.** Its
only `price` is the per-item product price, exactly as on the e-commerce side.
There is no delivery charge in any request or response, and no rider ETA — only
a live location once a rider is allotted.

**So the rate card was right after all, and the earlier recommendation here was
wrong.** I had written "get hyperlocal access and `quote()` calls a real pricing
endpoint". There is no such endpoint on either product. Shadowfax computes the
delivery fee and puts it on the merchant's invoice; it never tells the API.

The consequence is structural, not a gap to fill: **Shadowfax cannot be ranked
on a live fee the way Uber and Pidge are.** It gets a contracted rate card, or
it becomes a fallback courier used only when the others decline — and that is a
commercial decision, not a technical one.

**⚠️ The token is STAGING ONLY** — production 401s it — and the account is
attached to `harish` **disabled**. It must stay disabled: a staging token on a
live restaurant books orders into a sandbox no rider ever sees.

**Verified.** 1,953 passing, 21 skipped (52 Shadowfax tests, every fixture a
captured live response). No migration; the absent CHECK constraints verified
against the live database.

## 56. The restaurant delivers it themselves (2026-08-30)

A switch on the restaurant page that turns the delivery router **off** and puts
the kitchen's own rider on, with a fee they choose and a hard ceiling of ₹30.

### ⚠️ Not the same as `flat_delivery_fee`, and confusing them is expensive

§51's flat fee still **routes**: a courier is quoted, chosen by price, booked,
and the restaurant absorbs the gap between its fee and the courier's. This
turns the machinery off. Nobody is quoted, nobody is booked, and no
`deliveries` row is written at all — there is no third party to absorb a
difference from, because there is no third party.

Two columns, one migration:

    self_delivery            bool, default false
    self_delivery_fee_paise  bigint, NULLABLE — and that is the design

**⚠️ NULL is not zero.** NULL means "never configured"; 0 means "asked, and
they chose free delivery". Collapsing them would re-prompt a restaurant that
already decided, every time the page loaded — and it is exactly what makes
"configure it the first time" enforceable: the API refuses `self_delivery:
true` while the column is NULL.

It is its own column rather than reusing `delivery_fee_paise` so that switching
off and back on does not lose the number. A kitchen whose driver is off sick for
a day should not have to reconfigure.

### The switch has to be checked in three places, and they are three modules

    the fee shown        app/cart/service.py:calculate_totals
    no courier quoted    app/chat/navigation.py:_price_delivery
    no courier booked    app/orders/service.py:_queue_delivery

The third is the actual switch. It is checked **before** the courier lookup, on
purpose: a restaurant on self-delivery may well still have enabled courier
accounts, because switching to your own rider for the evening should not mean
tearing down credentials you want back tomorrow.

In `calculate_totals` the self-delivery branch sits **before**
`delivery_paise_override`. An override only ever carries a COURIER's quote, and
honouring one here would bill a diner an aggregator's price for a delivery the
kitchen is doing itself. The ordering states the precedence rather than trusting
that no caller ever passes one.

### The cap has exactly one definition

`SELF_DELIVERY_FEE_CAP_PAISE = 3_000` lives on the model. The Pydantic field
reads it (`le=SELF_DELIVERY_FEE_CAP_PAISE`), the console imports its own mirror
that is explicitly *not* the authority, and a test asserts the validator's
ceiling IS the constant. Three literals would drift, and the one that drifted
upward would be a real charge on a real diner.

### ⚠️ The autogenerated migration was thrown away

`alembic revision --autogenerate` produced twenty-odd operations that had
nothing to do with this change: JSON→JSONB rewrites on four tables, VARCHAR→Enum
alterations on five columns, and — worst — `drop_index('ix_deliveries_order')`
and `drop_index('ix_deliveries_status_col')`, two indexes the dispatcher's
candidate query depends on. That is pre-existing model/database drift, not this
change. Shipping it would have silently dropped those indexes in a revision
whose message says "self delivery". The revision was rewritten by hand to the
two `add_column`s; the drift is still there and deserves its own reviewed
revision.

### Two mistakes worth recording

**The running server was stale.** The card rendered, the toggle moved, and
nothing happened — because `uvicorn` had been started without `--reload` before
these fields existed, so `/api/admin/restaurants/{id}` was still returning a
payload without them. In JavaScript `undefined !== null`, so the console
concluded the fee *was* configured and skipped the very panel being tested. The
symptom looked like a React bug and was a process that needed restarting.

**A click before hydration does nothing, and looks identical.** Clicking the
switch immediately after a navigation toggled the checkbox natively — the track
even turned green — while React's `onChange` never ran. `next.config.ts` already
warns that a page through a tunnel "renders and then runs no effects at all";
this is the same class of symptom from a much more ordinary cause. Clicking by
element reference, after the page settles, is the reliable way to drive it.

**Verified.** 1,991 passing (14 new), and the whole flow driven in the browser
through the tunnel: switch on → fee demanded → ₹35 refused with the button
disabled → ₹20 accepted → card turns green and reads "No courier is quoted or
booked, and the diner is charged ₹20", with the audit row recording
`self_delivery false→true` and `self_delivery_fee_paise null→2000`.

## 57. The rider, and the four states a link may be in (2026-08-30)

§56 gave a restaurant the **switch** — `self_delivery` turns the courier router
off, nothing is quoted, nothing is booked. It did not give them the **rider**. A
kitchen with a driver standing in it had no way to reach that driver, and the
order sat at `preparing` until somebody remembered it.

    kitchen taps Ready  ->  rider's phone gets a link
    rider taps Start    ->  order becomes out_for_delivery, position recorded
    rider taps Delivered->  order completes, recording stops
    diner, throughout   ->  a Flow on WhatsApp, and a live page behind it

### `ready` needed no migration, and that is worth knowing why

`OrderStatus` gained `ready` between `preparing` and `out_for_delivery` — the
kitchen taps the first, the rider taps the second, and before this one state had
to mean both.

`orders.status` was **not touched**. `Enum(native_enum=False)` sizes its VARCHAR
from the longest member and creates **no CHECK constraint** — verified against
the live database in `d5b83f1c9a47`, which added the previous two states for the
same reason. `out_for_delivery` is 16 characters and still the longest; `ready`
is 5. A test asserts that, so the day a longer state is added the missing
migration announces itself.

Everything derived came along free: `_ALLOWED` (forward skips stay legal, so a
kitchen that ignores `ready` behaves exactly as before), `COUNTED`, and
`next_status()`.

### ⚠️ Three literals that would have gone stale, and one that already had

`COUNTED` was rewritten once because `(new, completed)` could not notice
`preparing` and `out_for_delivery` arriving — from that day the console left
every order in the kitchen out of its revenue. The same bug was sitting in a
second shape, in three places:

    app/orders/lifecycle.py  x2   (new, preparing, out_for_delivery)
    app/onboarding/migrate.py     IN_FLIGHT = the same tuple

Adding `ready` to that spelling would have told a diner asking to cancel a
**cooked** order "you don't have an order in progress", and let a BSP migration
run under live food. All three now read `IN_FLIGHT`, derived from `LIFECYCLE`
beside `COUNTED`. `_CANCELLABLE_FROM` gained `ready` deliberately: the stated
rule is "once food has left the shop", and on the pass it has not left — without
it a kitchen that taps Ready by mistake could never take it back.

### The run is not a `deliveries` row, and the separation is the feature

`app/models/self_delivery.py` is its own module because §56's whole invariant is
that a self-delivery order writes **no** `deliveries` row. Putting a rider's trip
in the courier module is how that gets quietly broken by somebody who opens the
file in six months and sees a table that looks close enough.

    delivery_partners   who does this restaurant's own delivering
    delivery_runs       one rider, one order, one trip — and the link
    delivery_pings      where they were, while the trip was live
    order_feedback      what the diner said afterwards

`RunStatus` (`offered | started | delivered | cancelled`) is its own enum for the
reason `DeliveryStatus` is: half of that one describes negotiating with a third
party, and there is no third party here. `uq_live_run_per_order` is
`uq_live_delivery_per_order`'s shape exactly — re-offering after a rider gives up
is a legitimate second row; two people carrying one order is not.

**A rider's word completes the order, where a courier's does not.** §49 refuses
to let a courier's `delivered` callback close a restaurant's books, because
`COUNTED` derives revenue from `OrderStatus` and a third party must not. A
self-delivery rider *is* the restaurant, on the restaurant's errand, with no
settlement behind it. The asymmetry is deliberate.

### ⚠️ The token cannot be recovered, and that decided the architecture

Only an HMAC of a link is stored — `login_codes.code_hash`'s idiom. The
consequence is not obvious and it shaped three things: **the plaintext cannot be
fetched later**, so it is minted at the moment it is handed over and exists in
memory for the length of one send.

That is why the rider's message goes out through a background loop that mints as
it sends (`RiderNotifier`, the seventh loop of the established shape, advisory
namespace `0x4E4B5303`), why the console's **Send to rider** button *rotates* the
link rather than showing it again — it is pressed precisely because the first
message did not arrive — and why re-minting is refused once a run is `started`,
since by then somebody demonstrably has a working link and revoking it strands a
rider at a door. Cancelling an order nulls the hash, which is what actually
revokes it.

> ⚠️ **`SECRET_KEY` must be set in the environment.** `config.py` mints a random
> one per process when it is unset, so a hash written by one worker verifies
> nowhere else and dies on restart. Sign-in has the same exposure today and gets
> away with it because a code lives ten minutes. A delivery link lives for hours,
> across replicas, and will not. Nothing can detect this — a wrong key looks
> exactly like a wrong token.

The diner's token is on `orders`, not on the run, and that is forced rather than
chosen: it is minted when the kitchen **accepts**, and a run may not exist for
another twenty minutes or ever. It also does not expire, which is the one place
it differs from a rider's: a rider's link is a key, this one is a receipt, and
somebody opening it next week to leave feedback is the thing working. What bounds
it is that a position stops being served the moment the trip ends.

### ⚠️ Automatic sending is correct and still capped, and not by code

The rider's link goes from **NOKVO's own number for every restaurant** — the
opposite of what `app/identity/sender.py` settled on for sign-in codes, and the
difference is worth stating. A sign-in code falls back to the restaurant's own
number because an owner whose connection is broken cannot receive a code sent
through it. A rider has no such circularity, so the argument that chain gave up
on holds in full: **one sender is one template**, rather than a template needing
approval on every WABA the platform ever onboards.

`SELF_DELIVERY_TEMPLATE` unset **refuses to send** rather than falling back to
text — a rider has never messaged NOKVO, so the 24-hour window is shut before the
first message exists, and text would deliver for nobody while looking from this
side exactly like it worked. An unset template is also *not* counted as a failed
attempt: an unconfigured deployment is one human fix, not a reason to abandon
every queued run separately.

**And what `PLATFORM_PHONE_NUMBER_ID` points at is a Meta TEST number.** A test
number may only message a handful of pre-registered recipients. The code path is
correct and the template is real; delivery is capped at that allowlist until a
production number clears review — §42's lesson, arriving from a new direction.
The console's **Send to rider** button (`wa.me`, from the restaurant's own phone,
no template and no window involved) is what keeps kitchens working meanwhile.
Same judgement §49 made when it put the courier tracking link on the console.

### The diner's Flow is static, so the map is a link

A WhatsApp Flow has **no map component**, and every flow here is static — baked
at send time, nothing fetched while open (§44). So the tracker keeps what a flow
is good at, a summary and a form, and "where is my rider" is answered at
`/t/<token>` in a browser where a map can actually be drawn. Building the
data-exchange stack — RSA keypair, AES-GCM, rotation, a health check — would have
bought a rider's position rendered as a sentence.

**⚠️ Its `flow_token` IS the order's tracking token, and that is the routing
design.** `app/api/webhooks.py` tells the cart and customize flows apart by a
`kind` on the diner's *session* — one slot, overwritten by the next cart. This
flow is sent on acceptance and answered whenever the diner gets round to it, long
after that slot has moved on. Reusing the tracking token means a submission finds
its own order by a hash lookup with no session state to go stale.

The map is **proxied through our API**, not drawn by the browser:
`google_places_api_key` is a server-side credential and a `NEXT_PUBLIC_*` copy
would publish it to every viewer of every tracking link — and it keeps the rule
about when a position may be drawn in exactly one place.

### ⚠️ Location, and where the boundary is enforced

`delivery_pings` is a **worker's location history**. Written only while a run is
`started`; the endpoint refuses one the moment it is `delivered`. That boundary
is in `runs.record_ping`, not in the page — "the browser stopped asking" is not a
privacy guarantee when a tab left open, a queued offline retry, or anyone holding
the token would keep writing. The diner's view gates on the run being live, not
on a ping existing, so an order looked at afterwards shows an old order and never
a person: serving the last known position after delivery keeps showing where
somebody was long after they stopped delivering — most likely their next stop, or
home. A fix vaguer than 2 km is dropped rather than stored, because a handset
indoors reports kilometres while it waits for GPS and a map that draws that as a
dot is confidently wrong.

**Retention is not yet decided.** The trail is kept indefinitely because nothing
deletes it, which is not the same as somebody having chosen that. It wants a
sweeper and a number.

### Two smaller decisions

**A rider is deactivated, never deleted.** `delivery_runs.partner_id` is
`ON DELETE SET NULL`, so a real delete anonymises every delivery that person
made — and "who carried this order" is the question asked when one goes wrong.
Re-adding a deactivated number *reactivates* rather than 409s: `uq_partner_phone`
makes a second row impossible, and the realistic way a rep hits it is a rider
coming back.

**Whose turn it is, is the oldest active rider — which is not a rota and does not
pretend to be.** Most kitchens have one. For a kitchen with three this always
picks the same person, and it is wrong *visibly* — the console shows who each
order went to. A real rota needs to know who is on shift and who is already
carrying something, and neither fact is collected.

**Verified.** 2,116 passing (96 new: 30 on the run state machine, 16 on the
tracker flow, 16 on the diner's view, 15 on partner CRUD, 13 on the rider's HTTP
routes, plus the migration round-trip and the derivation guards). Frontend
typechecks and builds; `/r/[token]` and `/t/[token]` are both server-rendered on
demand. The migration was hand-written — `--autogenerate` is still unusable here,
for §56's reason — and round-trips against a real engine, with the partial index
asserted by behaviour on both dialects.

**Driven in a browser, end to end**, against a seeded database: rider link
opens with the ticket, the bill and the door → **Start delivery** flips the order
to `out_for_delivery` → Chrome's own geolocation posts two real pings → the
diner's page reads *"Ravi is on the way — about 8.1 km away"* → **Mark
delivered** completes the order → the position is gone from the diner's page on
the very next load and the feedback form opens → five stars recorded. No console
errors.

⚠️ **The two pages must be same-origin with `/api`, and the first attempt proved
it the hard way.** Served from a separate port they render and then say "Can't
reach the server" — `cors_origins` is `["http://localhost:3000"]` and these are
opened by a rider, not by the console. That is not a bug to fix with a wider CORS
list: `runs.link_for` builds a FRONTEND path out of `PUBLIC_BASE_URL`, so one
origin serving both is the design, which is exactly what `next.config.ts`'s
`DEV_API_ORIGIN` proxy exists for. Worth knowing because the symptom appears on
a rider's phone, far from anyone who could diagnose it.

**Not done.** `SELF_DELIVERY_TEMPLATE` is unset and the template is not created
on NOKVO's WABA, so nothing has been sent to a real rider yet; the console's
manual link is the working path. `SECRET_KEY` and the Static Maps API are
deployment prerequisites, both unset — with no key the map is simply absent,
which the page handles, rather than a broken tile. The tracker Flow has never
been uploaded to a WABA, so its JSON is unvalidated by Meta: §46 records that
this is the one thing only an upload can check. And nothing has run against
Postgres — the model/database drift §56 found is still there, still unfixed, and
still ahead of any deploy of this.

## 58. Courier delivery becomes prepaid (2026-08-31)

Until now a restaurant on courier delivery cost NOKVO money before it paid any.
`self_delivery` defaults to false, `app/delivery/dispatcher.py` books a courier,
and `deliveries.booked_fee_paise` records a charge nobody funded. §51 shows the
gap between what a diner was billed and what a courier actually cost; there was
nothing on the other side of it.

A restaurant that wants NOKVO's delivery partners now tops up a **delivery
wallet** — minimum ₹500 — and every booking is debited at the price the courier
actually charged. Two rules follow, and both were chosen rather than inherited:

    balance > 0   ->  self_delivery: true  REFUSED, and it says how much is left
    balance == 0  ->  self_delivery: true  ALLOWED
    no wallet     ->  everything exactly as before

### ⚠️ The presence of a wallet row is the rollout flag

This is the single most important line in the feature, and it is one `if`.

`self_delivery` defaults to false, so on the day this shipped **every**
restaurant on the platform was nominally on courier delivery and not one had a
wallet. A rule spelled "no balance, no dispatch" would have switched off
delivery for all of them at once. **No row means this restaurant is not on the
prepaid model**, and it books as it always did. Staff open the wallet when a
restaurant is moved onto it.

Absence is "never configured", which is a different fact from zero — §56's
argument for a nullable fee, applied to a whole table. Three tests exist only to
hold that line, one at each enforcement point, because the failure mode is
platform-wide and silent.

### A balance column *and* a ledger

`delivery_wallet_entries` is the truth; `delivery_wallets.balance_paise` is a
cached `SUM`. Both exist because the debit happens on the booking path, and a
SUM over a table that grows with every delivery is a cost that grows with it —
`courier_stats`' argument for counters over a scan at decision time. The whole
risk of that design is drift, so a test recomputes the ledger and asserts they
agree after every kind of movement.

Amounts are **signed** — top-ups positive, debits negative — so the balance is
one expression. `kind` and a signed amount are otherwise free to contradict each
other: a `topup` of −50000 would type-check, pass review and quietly drain a
wallet. `CREDITS`/`DEBITS` say which way each kind must point and `_append`
refuses anything else.

### ⚠️ The webhook credits. The browser never does.

Razorpay's checkout hands the page a payment id and a signature, and the page
then POSTs them wherever we said. A page can send a different amount, a
different order, or a signature copied from a real ₹1 payment. So there is
**no "confirm my payment" endpoint at all**, and a test asserts the absence by
enumerating the router — the money appears when Razorpay says so, over a channel
a page cannot forge. README §42's lesson in a more expensive form: an
acknowledgement is not evidence.

`razorpay_webhook_secret` **fails closed**, and that is deliberately stricter
than `uber_webhook_secret` next door. Uber's path token is a second credential
and that route moves no money; this one credits a wallet, so unset is not
"checking is off" — it is "top up any wallet for anyone who finds the URL".
§23 records the day that confusion left a live endpoint accepting forged
payloads.

Idempotency is the **unique constraint on `payment_id`**, not the lookup above
it. Razorpay retries until it gets a fast 2xx, so redelivery is the normal case;
the lookup makes it a quiet no-op and the constraint is what holds when two
redeliveries arrive at once and both pass the lookup before either commits. An
application check alone loses that race, and losing it is real money.

The amount credited is **Razorpay's, not our intent row's**. If somebody paid
something other than what we asked for, the wallet gets what was actually paid;
inventing the difference in either direction is worse than recording what
happened.

### Two dispatch guards, and why one is not enough

    _queue_delivery      no `deliveries` row when the wallet cannot pay
    dispatcher._book     no booking, then the debit at the real price

They are different moments. The first runs in the console's transaction the
instant a kitchen accepts; the second runs in a background loop minutes later. A
wallet that could pay then may be empty now.

**⚠️ The check sits above the attempt counter, and that ordering is the whole
point.** It was written below it first, and the test caught it: five ticks and a
held delivery was abandoned to a human. An empty wallet is not a courier
refusing anything — no third party has been asked — so it burns no attempt, the
row stays `pending`, and a top-up releases it on the next tick. That last
behaviour has its own test, because it is the reason not abandoning it matters.

### ⚠️ Exactly one bounded overdraft is permitted

Affordability is asked against what the **diner was shown**; the debit is what
the **courier charged**, and §51 records that those differ. When the second is
higher the food is already on a bike: un-booking needs a cancel call that can
itself fail, and dropping the debit would lose a charge that really happened. So
the wallet goes negative by that variance, visibly, and `covers()` then refuses
the next one — which is what bounds it to a single delivery.

A negative balance does **not** block the switch to in-house. That is money
owed, not money held, and trapping a restaurant on courier delivery over a debt
is the opposite of what the rule is for.

### The warning has two channels and only one needs anything

`low_balance_warned_at` is raised once per dip and cleared by a top-up —
`orders.sla_warned_at`'s idiom, and a timestamp rather than a flag because "when
were they warned" is the question after somebody complains that delivery stopped
without notice. **The stamp means "warned", not "went low"**: it is set by
whoever actually sent the message, so a failed send is retried rather than
silently counted as done.

The **console banner** is gated on nothing and works today. The **WhatsApp
template** to the owner is config-gated (`WALLET_LOW_TEMPLATE`), unset refuses
rather than falling back to text, and carries `self_delivery_template`'s ceiling
unchanged: the platform number is a Meta test number, so automatic sends reach
only allowlisted recipients until a production number clears review. An
unconfigured channel stamps **nothing** — the banner is already telling them, and
marking twenty wallets as warned when nobody was is worse than not sending.

`WalletWarner` is the eighth loop of the established shape, advisory namespace
`0x4E4B5304`, and the slowest at two minutes: a wallet crossing a threshold is
not urgent to the minute.

**Verified.** 2,202 passing (86 new). Driven end to end over HTTP against a
seeded database: funded wallet refuses the switch and names the ₹500; a forged
signature is 403 and credits nothing; a correctly signed payment for an order we
never created is acked 200 and credited to nobody; an adjustment to zero; the
switch then accepted. Ledger sums to the balance, both audit rows written.
Frontend typechecks and builds.

**Not done.** `RAZORPAY_KEY_ID`, `RAZORPAY_KEY_SECRET` and
`RAZORPAY_WEBHOOK_SECRET` are unset and there is no Razorpay account, so no real
top-up has ever run — the checkout page itself is not built, only the endpoint
that opens an order for it. `WALLET_LOW_TEMPLATE` is unset and uncreated.
Nothing has run against Postgres, and the model/database drift §56 found is
still there and still ahead of any deploy. No restaurant has been put on the
prepaid model, which is why nothing has changed for anybody yet.

## 59. Customer support, and the first judgement in the ranking (2026-08-31)

The order tracker Flow (§57) carried a summary and, once the food arrived, a
rating. Below both there is now a support box: **what went wrong**, in the
diner's own words. It lands as a ticket the restaurant answers from the console,
and a ticket left unanswered costs them visibility in discovery.

    TRACK    summary + track your rider    (always)
    REVIEW   stars + comment               (delivered only)
    SUPPORT  what's the issue?             (always)

### ⚠️ Support is not gated on delivery, and the rating is

A rating collected mid-cook rates the wait — §57 records why that one is gated.
Support is the opposite case and the reasoning inverts cleanly: an order that
never turned up, a rider who cannot find the door, a missing item — **every one
of those happens while the order is still live**, and they are the whole reason
somebody opens the screen. A support box that only unlocked on completion would
be shut for exactly the period it is most needed, and the diner would message
the restaurant directly, which is the thing this replaces.

So `TRACK` has its own route into `SUPPORT` rather than routing everybody
through a form they cannot yet fill. Two terminal screens, which is the normal
shape for a flow with two different things to submit.

### ⚠️ Two hours after delivery — a deadline, not an opening

Added the same day, and the direction is the entire decision. "A diner may
complain within two hours after delivery" read strictly on its own would mean
the window *opens* at delivery — which is the rule the section above exists to
argue against, and would leave the diner whose order never arrived with nowhere
to go.

So it closes the window rather than replacing it:

    still cooking            no deadline
    an hour late on a bike   no deadline
    delivered 30 min ago     open, closes at delivery + 2h
    delivered 2h05 ago       closed
    cancelled 3h ago         open
    cancelled last week      closed

Two hours is long enough to eat the food and notice what was wrong with it, and
short enough that a restaurant is not answering for a meal nobody remembers.
Without any deadline the ranking penalty would have no horizon either — a
complaint about a six-month-old order could move a kitchen down the page today.

⚠️ **A cancelled order is measured from PLACEMENT, because nothing stamps a
cancellation.** `completed_at` is written on completion and there is no
`cancelled_at` column, so a window anchored to the cancellation cannot be
computed without a migration. Twenty-four hours from placement keeps it open
through the evening somebody's dinner was cancelled — precisely when they want
to say something — and still shuts eventually. A completed order with no
`completed_at` (they predate the column) falls back to placement too, which
closes the window on a data gap rather than leaving it open forever.

⚠️ **The refusal is spoken, not silent.** The Flow is static and baked at send
time, so it cannot hide the support screen once the window shuts: a diner can
still open it, type a paragraph and press send. Dropping that quietly is the
worst available outcome — they would believe the restaurant was ignoring them —
so the webhook answers with where to go instead. The same shape as the
early-rating refusal beside it.

**And the deadline governs raising a ticket, not answering one.** A restaurant
cannot wait two hours and have the complaint expire out from under the penalty.

### One flow, two submissions, and the key tells them apart

`REVIEW` completes with `rating`; `SUPPORT` completes with `issue`. Both carry
the same `flow_token` — the order's tracking token — so the order is already
resolved by the time `app/api/webhooks.py` looks at either, and the only
remaining question is which screen the diner finished on. No third flow, no
second token, no session state.

### ⚠️ The first reputation signal in a sort that had none

Discovery ranked by prefix match, then distance, then alphabet: three facts,
none of them a judgement. A restaurant sitting on unanswered tickets now sorts
below an equivalent one that answered theirs.

    sort key before:  (prefix match, distance, name)
    sort key after:   (prefix match, PENALTY, distance, name)

Three properties make that defensible rather than arbitrary, and each has a test:

* **Bounded.** `MAX_PENALTY = 2` — one or two overdue tickets score 1, three or
  more score 2, five hundred still score 2. A penalty that grew without limit
  would eventually be indistinguishable from delisting, and neither the
  restaurant nor a diner could tell "ranked down" from "closed".
* **Reversible, with nothing to forgive.** It is computed from live rows on
  every search rather than accumulated into a stored score, so answering a
  ticket lifts it on the next query. There is no decay to tune and no penalty
  box to let somebody out of.
* **Below the prefix match.** Somebody who typed the restaurant's name still
  gets that restaurant. Being behind on support should cost a kitchen
  *discovery* — being found by people who did not know about them — not the
  diners already looking for them.

The SLA is **24 hours**, because a kitchen closes overnight and a rule that
punished them for sleeping is a rule they cannot satisfy.

⚠️ **It runs on the busiest read path in the product**, and the only one with no
login in front of it. `penalties_for` is one grouped count over
`ix_support_open_by_restaurant`, bounded by the candidate set the search already
pulled — not a lookup per restaurant. A reputation signal that made search slow
would be removed within a week and the incentive would go with it.

### Closing is a real outcome, not a shortcut

`answered` and `closed` are both handled and neither is overdue. They are kept
apart because they are different sentences: answered means the diner was replied
to, closed means the restaurant dealt with it another way — a phone call, a
refund, a message needing no reply. **Without `closed` a restaurant would have
to invent a reply in order to clear a ticket, and that invented reply reaches a
real diner.**

`answered_at` is stamped by whichever came first and never moves again: response
time is measured to the *first* answer, so a later reply on a long thread cannot
quietly erase how long somebody originally waited.

Tickets are **not** deduplicated. A diner who writes twice has said two things,
possibly the same thing more urgently, and collapsing them hides the second.
What is bounded is the penalty, not the record.

### ⚠️ The email is collected and nothing sends to it

There is no mail vendor on this deployment — no SMTP, no SES, no ACS, nothing —
so a ticket reaches a restaurant **through the console and nowhere else**.
`restaurants.support_name` and `support_email` are collected from day one so the
address is ready when a sender exists rather than backfilled later, and so the
gap is a visible absence rather than an implied one.

This is a real hole and it is stated on the page itself: a rep who never opens
the console never finds out, and the penalty punishes them for precisely that.
The console banner and the admin form both say so in words.

### One bug the tests caught

`respond` and `close` originally ended `await db.refresh(ticket)` — which
expires the eagerly-loaded `order`, so the next attribute access was a lazy load
reached during Pydantic serialisation. `MissingGreenlet`, raised inside the
response encoder, where the traceback names neither the query nor the endpoint.
Both now re-read through `_owned`, which is what `app/api/orders.py` already
does after a PATCH, and `_out` guards with `inspect(...).unloaded` the way
`Order.delivery` does.

**Verified.** 2,259 passing (56 new). Driven end to end against a real engine:
a diner complains mid-order and the fresh ticket costs nothing; a day passes and
the kitchen drops below its neighbour; the restaurant replies and it is back on
the next query; and a search for the restaurant *by name* returns it first
throughout. The window walked through all six of its cases above. Frontend
typechecks and builds.

**Not done.** No email, as above. The reply reaches the diner through the
existing notification queue, so it is subject to the same 24-hour window as
every other outbound message — a diner who complained two days ago and has not
messaged since gets `skipped_window`, and nothing yet tells the restaurant that
happened. Tickets carry no category and no thread: one message in, one reply
back. Nothing has run against Postgres.

## 60. The tracker goes live, and three messages stop (2026-09-01)

Four messages used to arrive for one meal: cooking, ready, on its way,
delivered. They existed because the order tracker was **static** — baked at send
time, per §44 — so the surface that should have carried the state could not.

The tracker is now a **data-exchange Flow**. It reads the order on every open,
which is what allowed those messages to stop.

    opened when accepted          ->  "being cooked now"
    opened when ready             ->  "ready, waiting to be picked up"
    opened when out for delivery  ->  "out for delivery"
    opened when delivered         ->  "delivered"

One message, four answers, depending on when somebody looks.

### ⚠️ §44's judgement still stands for every other flow

The cart and the customize flow stay static, and that is not inconsistency. Their
data is fresh the moment the message leaves, so an endpoint buys nothing and
costs a keypair, a rotation procedure, a health check and a new failure mode.

An order is the case where it does not hold: it moves for forty minutes after
the tracker is sent. The stack was worth it here and is worth it nowhere else in
this product yet.

**The price is a real regression in failure modes.** A static flow renders from
the message itself and cannot fail. This one asks us on every open, so
`app/api/flows.py` being down is a flow that will not open. That is why `ping`
is answered honestly — a deployment that cannot decrypt refuses the health check
rather than claiming to be live and letting a flow be published against it.

### Three ways to get the encryption wrong that all look like it working

Each produces a well-formed response the client silently cannot open, with
nothing in our logs. Each has a test.

1. **Encrypting the reply under the request's own IV.** Meta specifies the
   nonce is the request IV with every byte inverted, precisely because a key
   must never encrypt twice under one nonce. Reusing it succeeds locally and
   fails on the phone.
2. **Returning JSON.** The body is a **raw base64 string** with `text/plain`. A
   JSON-encoded string is quoted, which is a different body.
3. **A cheerful `ping` from a deployment with no key.** It tells Meta the
   endpoint is live and lets a flow be published against it.

Two more that bite once: the last 16 bytes of the payload are the **GCM tag**,
not ciphertext; and `data.error_message` can arrive on any action — it is the
client saying it could not render what we last sent, and answering with that
same screen loops. The only correct reply is `{"data": {"acknowledged": true}}`.

⚠️ **A decryption failure answers 421, not 400.** That is Meta's own "your
public key is stale" signal: the client re-fetches the key and retries, which is
exactly the recovery a half-finished rotation needs. Any other code makes it
give up.

⚠️ **Rotation is two steps and the order is invisible if wrong.** Upload the new
public key FIRST, then swap `FLOW_PRIVATE_KEY`. Meta encrypts with whatever it
last accepted, so swapping the private half first makes every in-flight request
undecryptable — a 421 and a flow that will not open, with nothing naming the
cause. **Superseded by [§98](#98-every-tracker-was-encrypted-to-a-key-no-number-held-2026-09-09):**
the key is per tenant now, `python -m app.onboarding.flows keys` reads the
signature status back per number, and rotation is `repair_flows`' job rather
than an operator's. The private half still never touches disk — it goes into
the encrypted credentials bundle — because a key on disk beside the repository
reaches a backup, a laptop and eventually a screenshot.

### What still gets sent, and why it is not an oversight

    preparing   the tracker itself — this is its delivery vehicle
    completed   the hand-off (below)
    cancelled   KEPT
    order_slow  KEPT

⚠️ **A flow is PULL.** It says what is true when somebody opens it, and somebody
whose order is not coming has no reason to open anything. `cancelled` and
`order_slow` are the product reaching out to say what a diner cannot otherwise
learn — that their food is not coming and they have not been charged, and that
an order is late before it is auto-cancelled. §28 calls the second mandatory.

Deleting those two would be reading "no separate order updates" past the point
where it stops describing an update and starts describing the only warning
somebody gets.

### The last message is the only one that points elsewhere

`completed` no longer announces the delivery — the diner is holding the food,
and the tracker says so if they look. It is the one moment they are finished
with this restaurant and receptive to another, so it carries the discovery
hand-off:

> ✅ Order ND4K2P9 — ₹545. Enjoy!
>
> Message me any time to order again. And if you fancy something different next
> time, *NOKVO Dine* finds kitchens near you: https://wa.me/…

⚠️ **The restaurant's own bot sends it, and that is the only reason it is
allowed to exist.** NOKVO advertising inside a tenant's thread would be spending
their customer relationship without asking. It reads as a recommendation from
the kitchen because it is one — and it is the last message of a completed order,
not an interruption during one.

`PLATFORM_DISPLAY_NUMBER` is a new setting and is separate from
`PLATFORM_PHONE_NUMBER_ID` on purpose: the latter is Meta's opaque id and you
cannot build a `wa.me` link out of it. Unset falls back to the web surface
rather than printing an id at somebody.

### The endpoint has to be registered, or the JSON is refused

Meta validates `data_api_version` against a registered `endpoint_uri`, so
provisioning now passes one — built from `PUBLIC_BASE_URL` and
`DELIVERY_CALLBACK_TOKEN`, both of which the courier callback already needs.
With either unset the tracker is **skipped with a warning** rather than created
against a URI that 503s: a flow that opens to an error is worse than one that
was never sent.

**Verified.** 2,274 passing (24 new). Driven end to end with real Meta-shaped
encryption: health check answers `active` as `text/plain`; the same message
opened at four points in one order's life returns four different statuses; a
forged token gets a screen rather than a dead end; a reply sealed under the
unflipped IV fails to open, and one sealed under the flipped IV succeeds.

**Not done.** `FLOW_PRIVATE_KEY` is unset, no public key has been uploaded to
Meta, and the tracker JSON has never been re-provisioned — so the live path has
run only against a locally generated keypair, and Meta has never validated this
flow's `routing_model` or its `data_api_version`. §46 records that an upload is
the only thing that can check that. The three dropped messages are dropped in
code and have not been observed absent on a real phone.

## 61. The restaurant finally sees the graph (2026-09-01)

§26 built a taste knowledge graph and gave it exactly one reader: a diner's own
bot, through `graph.profile_for`. **Writes were never gated**, so it has been
filling up while `taste_graph_enabled` stayed `False` — real data that nothing
looked at.

The Analytics page was `count`, `sum`, and top five items by quantity. That
answers *what sold*. Four new surfaces answer *what your diners want*, and the
first of them is the thing no aggregate over `orders` can produce:

    dosa        17 diners  ⚠ no dish
    tandoori    13 diners  ⚠ no dish
    vegan       11 diners  ⚠ no dish
    paneer      34 diners  ·  1 dish

That needs the diner's concepts and the menu's concepts to meet in one closed
vocabulary, which is what §26 built and why its closedness is load-bearing: if
one restaurant could mint "creamy-ish" and another "extra creamy", nothing would
ever line up.

### ⚠️ The four safety rules live in `profile_for`, not in the schema

This is the whole reason a second reader is dangerous. `graph.profile_for`
applies allergen stripping, contradiction suppression, score/evidence floors and
diet-spice singularity **at read time**. A fresh `GROUP BY` bypasses all four,
and three of them fail silently. Each was decided again rather than copied:

| Rule | Transfers? | Why |
|---|---|---|
| **Allergen stripping** | **Yes, absolutely** | An allergen may only ever suppress, never support a claim. `diner_taste_edges` holds them; a naive aggregate reports "12 of your diners like dairy". |
| Contradiction suppression | **No** | Per diner it means one person asserted both — a shared family phone — and silence beats a wrong claim. Across diners, some wanting mushroom and others refusing it **is the signal**. Copying it would delete information. |
| `MIN_SCORE` / `MIN_EVIDENCE` | Replaced | Those bound confidence in one person's profile. The aggregate's equivalent is the cohort floor. |
| Diet / spice singularity | **No** | Per diner one diet wins. Across diners the distribution is the entire question. |

The two that do **not** transfer are tested as loudly as the one that does,
because a later reader "fixing the inconsistency" would be deleting real signal.

### The bug this caught, in the browser rather than in a test

The demand query excluded allergens from the day it was written. **The menu
query did not**, so `dairy` — implied by paneer, sitting legitimately on the
restaurant's own dish — became a column in the dish grid. It looked harmless:
demand for an allergen is always zero, so the column was all dots. But a grid
listing allergens beside counts reads as an assertion about them, which is the
one claim §26 says the graph may never make.

`test_allergens_are_absent_from_every_surface` checked gaps and emergence and
not `dish_concepts`. The test had the hole and the screenshot found it. Both are
fixed.

### ⚠️ The metric is a diner count, and it is deliberately not `profile_for`'s

That one is `weight × 0.5^(age_days/90)`, read-time and never stored.
Reproducing it in an aggregate needs either dialect-specific `POWER` and epoch
arithmetic — Postgres and the SQLite the offline suite runs on disagree — or
fetching every edge row, which `app/api/analytics.py`'s own docstring argues
against.

A count is exact, portable, indexed, and it is the number somebody can act on:
"41 of your diners want paneer" is a decision; a decayed float is not. Staleness
is handled by a **window** (180 days) instead of decay. The two numbers answer
different questions and the page says so.

### ⚠️ Nothing is materialised, and that is privacy rather than performance

`consent.forget()` is a hard delete — §26: "a `deleted_at` column that still
holds someone's dietary history is not erasure". A cached rollup would survive
it and quietly keep a forgotten diner in the counts. Every figure is computed
from live rows on every request, and a test asserts a forgotten diner leaves the
counts immediately. If this gets slow the answer is the index, not a cache.

### Its own flag, and its own WHERE clause

`taste_analytics_enabled` is **separate from `taste_graph_enabled`**, which
gates the cross-restaurant read path and is blocked on the App Review privacy
policy. Two different permissions; sharing a switch means one is eventually
flipped for the other's reason.

Every query is scoped `source_restaurant_id == rid` — the clause §26 calls the
most important line in the feature — which puts this in the tier
`consent.py:6-16` describes as needing no extra consent. **The load-bearing test
is that granting consent changes nothing**: if this reader ever grew
`profile_for`'s widening clause, consent would silently start feeding one
restaurant another's evidence and every other assertion would still pass.

The **cohort floor** is 5 diners, suppressing the *figure* rather than the page.
§26 sets k≥20 for a Phase-2 recommendation reaching a stranger, which is a
stronger disclosure than a count over one's own customers. ⚠️ **Suppressed rows
are zeroed server-side**, not hidden in the browser — sending the true number
with a "hide me" flag beside it puts it in the page source, where the floor
protects nobody.

### The charts, and three things the method caught

Hand-rolled SVG, no library, matching the console's existing bars. The palette
was **run through the validator, not eyeballed** — slots 1–4, worst adjacent CVD
ΔE 9.1 light / 8.4 dark, both PASS.

- **Diners and dishes never share an axis.** Demand gets the bars; coverage gets
  a number and a state. Putting both on one axis is the dual-axis mistake, and
  it invites a comparison between two things that cannot be compared.
- **The light run returns a contrast WARN** for aqua (2.74) and yellow (2.11) on
  a white card. A WARN is not dismissable: it obligates visible labels, which is
  why every trend line is direct-labelled rather than carrying a legend swatch.
  Two of four series would otherwise be unidentifiable.
- **Four series is where the palette stops.** A fifth slot puts yellow beside
  orange, which fails the all-pairs floor — so the API truncates, not just the
  renderer.

Small multiples for the taste profile sidestep needing eight hues at all: one
panel per concept family, each a single series, so no legend and no CVD question.

Three more found by looking at it rather than by testing it: covered bars
rendered with no fill; two columns both labelled "spicy" (`hot` the spice level
and `spicy` the attribute share a label, and unlike the family panels a grid has
no heading to disambiguate them); and every trend line diving on the final
partial week, which always reads as a collapse. The last is fixed by charting
**complete weeks only**.

### One thing tightened in passing

`projector._apply_items` selected `MenuItemTasteEdge` by `menu_item_id.in_(...)`
with **no `restaurant_id` filter**. Safe, because the ids came from the signal's
own restaurant — but safe by where the ids originated rather than by anything
the query said, and implicit tenancy is the pattern a later reader copies
somewhere it is not true. It now states its scope, as every query in
`app/taste/analytics.py` does.

**Verified.** 2,298 passing (48 new, of which 7 are the cross-tenant leak suite
built on §26's two-restaurant fixture — no shared dish name, overlapping
concepts, so no assertion can pass vacuously). Driven in the browser against a
seeded restaurant with 261 diner edges: the gap list named six concepts the menu
genuinely lacks, the grid came back allergen-free and demand-ordered, and the
trend showed four separated lines over twelve complete weeks. Frontend
typechecks and builds.

**Not done.** `TASTE_ANALYTICS_ENABLED` is `False`. Nothing has run against
Postgres, so the new composite index has never been exercised on a real planner
— the SQLite suite asserts it exists and nothing more. `python -m app.taste.build`
must have been run per restaurant or every chart is honestly but uselessly
blank, and no production restaurant has been mapped. The demo data was seeded,
not accumulated: no chart here has yet been drawn from signals a real diner
produced.

## 62. Consent moves to checkout, and the graph finally crosses (2026-09-01)

§26 built a cross-restaurant taste graph and called that its entire goal. It was
never doing it. Two independent reasons, and only the first was written down:

1. `taste_graph_enabled = False`, gating the read at `composer.py:363`.
2. **Nobody had ever been asked for consent.** `CONSENT_PROMPT`, `CONSENT_YES`
   and `CONSENT_NO` existed in `consent.py` and were referenced **nowhere else
   in the application**. The only importer was the server-to-server
   `/api/diner` router. Nothing in the WhatsApp path sent the prompt, handled
   the buttons, or handled `FORGET ME`.

The second is the one that mattered. `shares_across_restaurants` was False for
every diner, so this never took its widening branch:

```python
conditions = [DinerTasteEdge.diner_id == diner.id]
if not consented:
    conditions.append(DinerTasteEdge.source_restaurant_id == restaurant_id)
```

Flipping the flag alone would have lit up the read path and produced **nothing**
— every profile still scoped to the calling restaurant, which is the
within-restaurant tier §61's analytics already reads. Both had to change.

### The ask moved to checkout, which reverses a §26 decision

§26: *"Asked after a first completed order, never on first contact — asking a
stranger for a data permission before they have received anything converts badly
and clutters the one greeting that has to work."*

It is now on the **address screen of the cart Flow**, beside the terms and
privacy policy — so it is asked on the *first* order, before anything has
arrived. The trade is deliberate: a diner at checkout is already accepting terms,
so this is one consent moment rather than an extra interruption a day later, and
it removes the separate prompt §26 never actually shipped.

### ⚠️ Two ticks, and folding them into one would have been the bug

```
[ ] I accept the Terms and Privacy Policy          required
[ ] Remember what I like, so other NOKVO           not required,
    restaurants can suggest dishes for me          not pre-ticked
```

The brief was "consent will be taken when they accept the terms and conditions
and privacy policy". Taken literally — one box meaning both — that is the exact
pattern DPDP forbids: consent must be *specific* and *unbundled*, and agreeing
to the terms of this order is a different permission from letting other
businesses see your tastes. It also contradicts §26, which makes the consent
**text** the agreement.

So they are **co-located, not bundled**: one screen, one submit, two ticks. The
policy link sits above them, because a checkbox above the thing it refers to is
one nobody has had the chance to read.

### ⚠️ The consent fails closed; the address convenience fails open

Both are `OptIn`s on the same screen and they read absence in opposite
directions:

```python
save  = response.get("save") is not False   # absent means YES
taste = response.get("taste") is True       # absent means NO
```

An older flow with no `save` box must not stop us remembering an address. A
missing `taste` box must never grant a permission to share somebody's
preferences with other businesses. Fail open for a convenience, fail closed for
a consent — and the asymmetry is asserted in a test so it reads as chosen.

### ⚠️ The box is seeded, or the permission evaporates

The screen is the diner's *current* answer, so unticking it withdraws consent —
a permission that could only ever be granted would not be consent. But the Flow
is static, so a box that always rendered empty would **silently revoke on the
next order** from anybody who simply did not notice it.

`init-values` seeds `taste` from what they answered last time. `terms` is
deliberately **not** seeded: it is `required`, so every order is a fresh
acceptance rather than one made once in March and inherited.

### `FORGET ME` now exists

`consent.py` has always told diners *"Reply FORGET ME any time to erase it"*.
That was a data-protection promise routed to an intent classifier. It is now a
keyword short-circuit in `webhooks.py`, ahead of the pipeline and inside the
idempotency claim, matched loosely — spacing, case, a trailing full stop, and
`forget my data` — because a command that only fires on an exact string fails
for the person who most wants it to work.

Recording consent **never raises into the order path**. A failed write must not
cost somebody their dinner; the permission can be asked again on the next order,
the meal cannot.

### Verified end to end, and this is the thing that had never happened

A diner forms a taste at Spice Route (paneer, creamy, vegetarian, mild) and then
messages Curry Leaf — two menus with **no dish name in common**:

    before the tick   B sees: likes=[]           rendered: ''
    they tick it      shares=True, version=1
    after the tick    B sees: likes=[paneer, creamy]
                      shortlist from B's OWN menu: [Malai Kofta]
    they untick it    B sees: likes=[]

And the block that reaches the prompt names no restaurant, no slug, no dish of
A's, and not the word "restaurant" — asserted, not assumed.

**Verified.** 2,315 passing (17 new). The cross-tenant leak suite still passes
unchanged, which is the assertion that matters most: consent widens what one
restaurant sees of a diner's *concepts*, and nothing else.

**Not done.** ⚠️ **`POLICY_URL` is unset and the privacy policy has not been
rewritten.** §26's first blocker was that the policy must describe
cross-business preference sharing, and moving the ask to checkout moves that
burden entirely onto that document — the tick beside it means nothing until it
says what is shared. The flag is on in code and this is the remaining gate in
fact. App Review has been pending since 2026-08-16 and this changes what the app
does with message data. The Flow has not been re-provisioned, so no diner has
seen the new screen, and `CONSENT_VERSION` stays at 1 — the scope of what is
shared has not changed, only where it is asked, and §26's rule ties a bump to
the former.

---

## 63. A menu, pasted as JSON (2026-09-01)

The PDF importer (§30) has one job and does it well: a machine reads a menu
card, guesses at forty dishes, and a human ticks the ones it got right. But it
answers only the case where the menu exists as a picture. A rep onboarding a
restaurant that already has a POS export, a spreadsheet, or a menu somebody
pasted into an LLM has none of that machinery to gain from — they have the data,
and what they want is for it to be on the board.

So there is a second way in, at `POST /api/menu/import-json` (the owner's
console) and `POST /api/admin/restaurants/{id}/menu-json` (a rep during
onboarding). Both are three lines wrapping `app/menu/routes.py:import_json`,
the same dual-mount arrangement §30 uses, because `app/core/admin.py` keeps the
two route families apart deliberately and neither this nor the frontend should
invent a third opinion about which one a caller belongs to.

### ⚠️ There is no review step, and something had to replace it

This is the decision the rest of the section hangs off. §30's review screen
exists because **an extractor's guess must never reach a diner unchecked**.
This path has no extractor. The operator typed the JSON, so a review screen
would show them the list they just pasted — theatre, and theatre that trains
people to click through review screens.

Three rules stand in for it, and each has a test named after it:

| Rule | What it protects |
|---|---|
| **A duplicate is skipped, never updated** | Nothing already on the menu can change. A paste cannot silently move a price a diner is being quoted. |
| **The price bound refuses paise** | `MAX_PRICE_RUPEES = 10_000`. See below. |
| **One transaction** | A half-imported menu is worse than none, because the operator cannot tell which half. |

⚠️ **Skipped, not updated, is a real trade and not a free win.** A second paste
of a *corrected* JSON does nothing to the dish it was correcting — the operator
has to delete it first. Accepted deliberately: this codebase spends most of its
rules on not letting a price move under a diner, and an import path that
overwrites prices in bulk is the largest hole anybody could open in that.

Matching is on **case and whitespace only** (`_fold`), never fuzzy. The same
reasoning as `app/taste/vocabulary.py`'s refusal to fuzzy-match: there a
near-miss writes a durable wrong belief about a person, here it silently drops a
dish the restaurant meant to sell. "Paneer Tikka" and "Paneer Tikka Masala" are
two dishes, and any matcher loose enough to unify them is one that loses menus.

Duplicates **within a single paste** count too, with their own reason string. A
JSON listing one dish twice is a mistake in the paste rather than in the menu,
and importing both produces two rows differing only by a slug suffix.

### ⚠️ Prices are in rupees here — the one exception to §5

Everywhere else in this system money is an integer of paise and never a float.
`app/schemas/menu_json.py` takes `price` in **rupees**, as a float, and converts
once. It is the only boundary that does this, and the reason is that a human is
typing off a menu card that says ₹380. Making them write `38000` for a price
they can see printed in front of them is the kind of demand that produces a
₹3.80 biryani on somebody's first day.

Two guards make the exception safe:

- `int(round(price * 100))`, never `int(price * 100)` — `int(3.7 * 100)` is
  **369**, because 3.7 has no exact binary representation. That is a real
  one-paise-per-dish error and the sort that survives review because nobody
  looks at the last digit.
- `MAX_PRICE_RUPEES = 10_000` refuses `38000`, which is exactly what somebody
  who has seen `price_paise` in the API will type. The bound is not about
  expensive food; it is about catching the unit mistake this format invites.
  Nothing in India's food delivery is a ₹10,000 dish, and a restaurant that
  genuinely sells one can add it by hand.

`extra="forbid"` on the item schema, so `"pirce": 380` is an error rather than a
free dish. `spice` outside `none | mild | medium | hot` is **refused rather than
coerced to null** — that field is read by the cart, the composer and the taste
mapper, and a silent null drops the dish out of every spice-aware path with
nothing to show for it.

Validation errors come back as **one sentence naming the item and the field** —
"item 12 (price): Input should be less than or equal to 10000" — rather than Pydantic's
nested dump. A forty-dish paste with one bad price otherwise produces a wall of
detail nobody reads.

### ⚠️ The paste writes tags and ingredients, and that is load-bearing

§30's `publish()` writes only category, name, price, description, veg and spice,
because a PDF extractor cannot produce anything else. This path writes the full
dish — `tags`, `ingredients`, `available`, `popular` and the macros.

That is not completeness for its own sake. `app/taste/mapper.py` derives a
dish's position in the knowledge graph almost entirely from `tags`,
`ingredients`, `veg` and `spice`. A dish imported without them is **invisible to
§26 and everything built on it** — the recommendations, the gap analysis in §61,
the heat grid — while looking perfectly correct on the menu page. That is the
worst kind of failure this product has: silent, and only visible in a feature
nobody is looking at when they import a menu.

### ⚠️ And nothing was re-mapping the graph after *any* menu change

Found while building this, and it is wider than the importer.
`MenuTasteMapper.map_restaurant` is called from exactly one place:
`python -m app.taste.build`. **Every** console path that adds, edits or deletes a
dish leaves `menu_item_taste_edges` stale until somebody runs that CLI by hand.
With §62 having just switched cross-restaurant recommendations on, that is a
graph quietly drifting away from the menus it describes.

The JSON importer now re-maps on the way out, so a pasted menu is at least never
*born* invisible. Three properties of how it does that matter:

- **After the commit, and best-effort.** The dishes are already saved. A mapping
  failure degrades the graph, which is recoverable by rerunning the CLI; failing
  the import loses work the operator did, which is not.
- **The `except` rolls back.** `map_restaurant` is delete-then-insert and commits
  at the end. Catching its failure without a rollback leaves the session holding
  a dead transaction, and the *caller's* next statement dies on an error that
  has nothing to do with it — the staff route's audit row did exactly that
  before this was fixed. The rollback also restores the edges the delete had
  already removed: a mapping that fails halfway must leave the graph as it was,
  not empty.
- **An unseeded vocabulary is skipped, not attempted.** A deployment that has
  never run `app.taste.build` has no `taste_nodes` rows, so every edge fails its
  foreign key. One indexed existence check turns a stack trace per import into
  an honest `taste_mapped: false`.

Re-mapping the other menu paths is still open, and is the right fix rather than
this one; it belongs wherever a dish is written, not in one importer.

### The console

`components/menu/MenuJSONPaste.tsx`, mounted on the owner's menu page beside
"Import a menu from PDF" and on the staff restaurant page under the delivery
cards. Same one-component-two-consoles arrangement as `MenuImport`; the base
path is a prop.

- The JSON is **parsed in the browser first**, so a missing comma is a caret
  position from the browser's own message rather than a round trip and a 422.
  No rewording beats "Unexpected token } in JSON at position 412".
- "Prices are in rupees" is said **on the screen**, in bold, above the button.
  The backend bound catches the mistake, but a caught error is worse than one
  that never happens, and the people most likely to make it are the ones who
  have seen the API.
- The result **names every skipped dish and why**. "3 skipped" on a forty-dish
  paste sends somebody comparing two lists by eye; the names end that in a
  glance, and the reason says whether it was the menu or the paste.
- A paste that added nothing **stays in the box**. The operator is about to edit
  it and try again.

### Verification

`tests/api/test_menu_json_import.py` (14) covers the three rules, both accepted
JSON shapes, rupee conversion, the paise guard, case-insensitive category
matching, the error message naming its item, and the staff audit row.
`tests/taste/test_json_import_mapping.py` (5) lives with the taste suite because
it needs the seeded vocabulary: a pasted dish reaches the graph, dishes already
mapped stay mapped across the rebuild, a paste that adds nothing does not touch
it, **the rebuild stays inside one restaurant** (two-tenant fixture — §26 calls a
cross-tenant fault the failure that ends the Tech Provider relationship, and
`test_no_cross_tenant_leak.py` warns that a single-tenant fixture makes that
assertion vacuous), and an unseeded vocabulary is skipped rather than thrown.

Suite: **2,341 passing, 21 skipped.** No migration — this writes existing
columns only.

---

## 64. /dine becomes a marketplace (2026-09-01)

`/dine` was a chat panel and nothing else: a blank prompt, four suggestion
chips, and no way to look at what exists without typing a sentence first. That
asks the diner to do the hard part — knowing what they want — before the
product does anything for them.

It is now a marketplace. Kitchens near you, in rails, with the concierge docked
at the bottom as a pill that expands into a sheet over the grid. The chat is
unchanged in behaviour and moved wholesale into
`components/dine/market/ChatDock.tsx`; every rule it had already learned about
autoscroll, pinning and stale option buttons came with it.

### ⚠️ The radius binds recommendations, and it binds the bot too

The rule asked for was "nothing recommended further than 2 km". Two things were
measured before building to it, both against the 12 fixture kitchens, which span
Hyderabad with a median pairwise gap of 7.8 km — share of random points in the
city box:

| radius | sees nothing | sees 2+ kitchens |
|---|---|---|
| 2 km | 40.6% | 17.1% |
| **3 km** | **17.1%** | **57.7%** |
| 4 km | 4.6% | 85.0% |
| 5 km | 0.4% | 95.6% |

3 km is where the curve turns. At launch density — ten to thirty real kitchens —
a 2 km cap does not read as a careful product, it reads as an empty one. So
`discovery_radius_km = 3.0`, with **2.0 written into the config comment as the
target** to tighten to once coverage supports it. One settings change, no code
change.

⚠️ **The cap applies to `find_places` as well as to the marketplace.** Every
kitchen the model names arrives as a card under prose telling the diner which to
pick — that is a recommendation by any honest reading, and a bot naming
somewhere 9 km away while the grid beneath it capped at 3 would have made the
cap decoration. `tests/discovery/test_places.py` asserts it.

A live consequence worth knowing: a craving that only matches a kitchen outside
the radius now returns **no cards**, and the bot says it could not find that
here rather than offering the far one. That is the rule working, not failing.

⚠️ **Browse bands are not picks.** `A bit further · 3–6 km` and `Further afield`
carry `is_recommendation=False` all the way to the client, which renders the
distinction rather than treating all rows alike. Hiding the rest of the city
from somebody in a thin neighbourhood serves nobody; calling it a
recommendation would break the promise.

### ⚠️ This surface has no user, so "personalised" had to mean something else

`app/chat/api.py:79` and §33: `/dine` takes **no phone number, ever**, and the
model is instructed never to ask for an address. The taste graph is keyed on
`wa_id`. **It cannot personalise this page** — there is no identity to
personalise against, and inventing one here would undo the thing §33 exists to
protect.

So "different for each visitor" is built from four signals that carry no
identity at all: where they are, what time it is in the kitchens around them,
whether those kitchens are open, and a rotation seed the browser makes up per
visit and forgets when the tab closes.

### ⚠️ The alphabet was ranking this product, and nobody chose it

Every sort in `app/api/discovery.py` used to end with `r.name.lower()` — the
final tiebreak, on the busiest read path in the product, with no login in front
of it. **"Amma's Tiffin Room" outranked "Wrap District" for every diner, on
every tie, forever**, and it got worse as kitchens were added. It was there
because a sort needs a deterministic last key and the alphabet was the one to
hand.

The rule that replaced it, in one line: **tier on facts, rotate inside the
tier.**

1. **Tiers are facts** — open or not, support standing (§59, reused), distance
   band. Nothing in a tier is a judgement or a purchase.
2. **Distance is banded (≤1 km, 1–2 km, 2–3 km), not sorted raw.** Raw
   kilometres are their own unfairness: the kitchen 300 m away is first for that
   diner forever and the one at 2.9 km is never seen. A diner cannot tell 300 m
   from 600 m; they can tell a walk from a ride.
3. **Inside a band, order by `blake2b(seed, restaurant_id)`.** Equal kitchens get
   equal expected top placement across the population.
4. **The seed is per-visit and anonymous** — `sessionStorage`, never a cookie,
   never stored server-side, never read from the URL. Stable within a visit so
   cards do not shuffle under a thumb; different across visitors so exposure
   spreads.
5. ⚠️ **A seed cannot buy placement.** It orders kitchens WITHIN a tier and can
   never move one across a band, outrank a nearer kitchen, or escape a support
   penalty. `test_a_seed_cannot_buy_placement` runs 300 seeds against it.
6. **The new-kitchen lift is bounded and expires** (`discovery_new_days`), and it
   is claimed BEFORE the generic rails — a kitchen may hold at most two rails,
   and a new one that spent both on rails it did not need would find the one rail
   that exists to make it findable already empty.
7. **No paid placement.** Recorded here as an explicit non-goal so it cannot
   arrive later unlabelled. If it ever does, it is labelled on the card.
8. **The rule is disclosed on the page.** Every rail carries "Why these?", and
   the sentence ships FROM THE SERVER with the rail, written beside the code that
   did the ranking — so it cannot drift into marketing. A restaurant that thinks
   it is being buried can read the rule that buried it.

⚠️ **"Fair" is asserted statistically, because it is not a property of any one
response.** Every response is *an* order and any order looks arbitrary from
inside. `test_equal_kitchens_share_the_top_slot` samples 400 visitors across four
identical kitchens and requires each to lead between 15% and 35% of the time.
The alphabetical tiebreak scores 100/0/0/0 on it — which is exactly what it was
doing in production, invisibly.

### ⚠️ Popularity is bucketed, never sorted

The no-location fallback (`Around the city`) needed an ordering and order volume
was the obvious one. It is also the rich-get-richer ratchet the rest of this
design removes: the busiest kitchen wins the top slot, the top slot makes it
busier, and a kitchen that opened last month can never catch up however good it
is. So non-demo orders in the last 30 days are counted into **three coarse
buckets**, and the rotation decides inside each. 400 orders and 40 orders sit
together and take turns. Thresholds are fixed rather than quantiles over the
candidate set — quantiles would mean a kitchen's bucket changed with who else was
nearby.

### Two bugs the live run found

⚠️ **A bounding box is bigger than the circle inside it.** Candidates are found
with a lat/lng box (portable to the SQLite offline suite, which PostGIS is not,
and a full scan on this path is not acceptable either). The box was drawn at
`discovery_browse_km`, so it admitted a scatter of kitchens past that distance
through its corners **and nothing else** — "Further afield · over 6 km" showed
one of the five kitchens that qualified and presented it as the rest of the city.
`discovery_reach_km = 25.0` is what makes the box wider than the widest band, so
the rail means what it says.

⚠️ **A rail that surfaces nothing new is noise.** In a thin neighbourhood — the
common case at launch — two kitchens in range made "Near you", "New on NOKVO"
and "Under ₹200" the same two cards three times over, which reads as a bug
rather than as a small neighbourhood. A rail whose kitchens are all already on
the page is dropped.

### The cover image

`restaurants.cover_image_url` is new, nullable, and set on the staff restaurant
page. The card resolves three tiers: the kitchen's own photo, else its first
available dish photo, else **a typographic cover** — the initial in Instrument
Serif over a hue derived from the slug.

⚠️ **Tier three is the common case, not the fallback.** No fixture carries a
photograph and a real restaurant may never upload one, so a card that only looks
finished with a photo is a card that mostly looks broken. Twelve photo-less
kitchens render as twelve different things rather than twelve grey boxes. The
colours live in `.dine-cover` rather than inline because an inline `oklch()`
cannot answer `prefers-color-scheme`, and both lightness sets were checked on
screen.

⚠️ **Not accepted by the JSON menu import**, though §63's plan said it would be.
A menu payload that also mutates the restaurant is a second thing happening
inside an endpoint named for the first, and the cover is one field on the same
onboarding screen. The form is the right place for it.

### The layout

`app/dine/layout.tsx` used to hold the page to `h-dvh` with `overflow-hidden`,
so the chat's `flex-1` thread had a definite height to resolve against and the
composer never fell below the fold. A marketplace must scroll, so that is no
longer available — but the constraint was not wrong, it was in the wrong place.
It now lives inside `ChatDock`, which is the thing that actually needed it. The
page scrolls; the sheet does not.

⚠️ **The dock carries no `overflow-hidden`.** The composer's type-ahead panel is
`absolute bottom-full` — it opens upward, out of the dock — so clipping there
would hide search results behind the dock's own top edge.

⚠️ **The dock is never gated on location.** The marketplace waits for
coordinates; the chat does not, and requiring them would make a stranger's first
message fail on the one surface built for strangers (`app/chat/api.py:57`).

### The location gate has three states, not two

⚠️ **A browser that has BLOCKED the permission cannot be prompted again from
script.** `getCurrentPosition` fails instantly and silently, forever. A gate
that only knows "asked" and "granted" therefore renders a button that does
nothing at all for anybody who tapped Block once. The denial is caught by code
(`PERMISSION_DENIED`), named, and answered with the only thing that works —
telling them where the switch is — beside a city-wide browse.

Grant rates on mobile in India run about 60–65%, so roughly a third of arrivals
reach that branch. A blank screen for them would be a worse answer than an
honest list.

### Verification

`tests/discovery/test_market.py` (20) and `test_market_migration.py` (4): the cap
on every recommendation rail, a browse band that is never a pick, a
null-coordinate kitchen never entering a radius result, the statistical fairness
property, seed stability, the seed unable to buy placement, banding, the rail
cap, the far band being the city rather than box corners, redundant rails
dropped, the new-kitchen lift reaching a kitchen the spine did not and expiring,
meal windows from local time, a kitchen matching no window appearing in all of
them, popularity buckets, demo orders excluded, and every rail able to explain
itself.

Driven end to end in Chrome against a local Postgres with geolocation overridden
— all three gate states, both themes, rotation confirmed live (two kitchens at
0.9 km swapping the top slot across seeds, where the alphabet would have given
Amma's all of them), and the chat verified inside the dock with routing,
streaming, option buttons and cards.

Suite: **2,366 passing, 21 skipped.**

---

## 65. The NOKVO Dine bot, and a tax invoice for every order (2026-09-01)

§26's memo describes NOKVO Dine as "a central discovery bot plus a private AI
agent per restaurant". The per-restaurant agents have existed since §2. **The
central bot never did.** §60 has been telling diners to go and find it since it
shipped — at a number that answered as a single restaurant.

The +1 test number (`1342343178954784`, test WABA `1883338595976435`) is now
that bot. One message greets and asks; two buttons answer.

    NOKVO Dine
    Hi! 👋 I'm NOKVO Dine — I help you find somewhere good to eat, and I
    keep hold of your past orders.

    What would you like to do?
       [ Find a place ]  [ My orders ]

⚠️ **ONE MESSAGE, NOT TWO.** A greeting followed by a separate "what would you
like?" is two buzzes for one thought, and the second arrives while the first is
still being read. The question is the body of the message that carries the
buttons.

⚠️ **TWO BUTTONS, AND META ALLOWS THREE.** `whatsapp_api.py` records that the
interactive types truncate past their limits **silently**, with nothing on the
diner's phone to say so. The third slot is the entire budget for anything added
later, and the button titles are checked against the 20-character cap in a test.

⚠️ **NO MODEL CALL ANYWHERE IN THE BOT.** Its whole job is to hand out one of
two links. A model would add a token bill, a latency budget, a routing tier that
can fail and a way for the greeting to say something nobody wrote — in exchange
for nothing, because there are exactly two things a diner can want here and both
are buttons. The restaurant agents are where a model earns its place; the front
door is not.

### What this replaced, and why it was safe to

That number ran the stdlib ordering demo — `webhook.py` → `agent.py`, "Welcome
to Spice Route Kitchen", menu, cart, checkout. §6 kept it frozen because it was
"the exact code path a reviewer may re-test".

**App Review was approved on 2026-08-26**, so that constraint is gone, and this
completes **P4** on §6's own roadmap: the Meta webhook is cut from `webhook.py`
to FastAPI. The stdlib files stay in the tree — they are the DRY_RUN harness at
§1943 and the recorded history — they are simply no longer wired to a number.

**One manual step: repoint the callback URL in the Meta dashboard** to
`/api/webhooks/whatsapp/meta`. The signature check there is the same
`X-Hub-Signature-256` verification, already failing closed.

### ⚠️ The branch is guarded twice, and the order matters

`app/api/webhooks.py` reaches the bot only when `resolve_tenant` returns **None**
*and* the number matches `platform_phone_number_id`. Both, in that order. A
misconfigured `PLATFORM_PHONE_NUMBER_ID` can therefore at worst do nothing — it
can never divert a restaurant's diners to a bot that has no menu and no cart.
`tests/channels/test_webhooks.py` proves the first guard fires, with a
two-number fixture, because one number would make that assertion vacuous.

`app/channels/routing.py` no longer warns "unknown phone_number_id" for the
platform number. It resolves to no tenant on *every* message by definition, and
warning about it would drown the three cases that matter in the one that is
working correctly.

### ⚠️ The order-history link is the widest credential this system issues

`/t/<token>` opens one order. `/h/<token>` opens **every order a phone number
has ever placed, at every restaurant** — what somebody eats, when, where they
live and what they spend. Four things bound it:

- **Signed, not stored**, which inverts `app/self_delivery/tokens.py`'s rule on
  purpose. That module stores an HMAC of a random token so "a leaked backup is
  not also a leaked delivery". Here there is no parent row to hang a hash on, so
  the token carries its own proof: a signature over the `wa_id` and an expiry.
  There is no row to leak at all. What it gives up is per-link revocation.
- **Short-lived** — `platform_history_ttl_minutes`, an hour — which is what
  stands in for revocation. A forwarded screenshot ages out. **The expiry is
  said out loud** in the WhatsApp message and again on the page, because being
  told beforehand turns "broken" into "tap the button again".
- ⚠️ **An `aud` claim, and this is not ceremony.** Console session cookies are
  signed with the **same key**. Without the audience check one could be pasted
  in where the other is expected — and a session token names a *user id*, which
  would then be read straight back as a phone number.
- **Minted per tap.** Nothing is cached.

⚠️ **Expired, forged and never-existed are all 404.** Three answers would tell an
unauthenticated caller which of them they had. And ⚠️ **an order code is not a
credential**: codes are short and quotable by design, so the document route
checks the order belongs to this token's diner. Without that, a valid token for
one diner would open any order in the system.

⚠️ **It is deliberately cross-tenant**, which almost nothing here is. Every other
read path is scoped by `RestaurantId`; this one is scoped by `diner_wa_id` and
there is no restaurant filter to forget. That is correct — it is the diner's own
data crossing a boundary that only ever existed to protect restaurants from each
other — and it is why the two-diner test is the one that matters.

### The GST tax invoice

Rule 46 of the CGST Rules sets what a tax invoice must carry, and most of it was
not in the schema. `restaurants` gained `gstin`, `legal_name`,
`registered_address`, `state_code` and `sac_code`; `menu_items` gained
`hsn_code`; `invoices` and `invoice_lines` are new.

⚠️ **AN INVOICE IS A SNAPSHOT, NOT A VIEW, AND THAT IS THE WHOLE REASON THE
TABLE EXISTS.** Everything on it could be derived from `orders`, `order_items`
and `restaurants` — and deriving it would be a bug. A dish renamed, a price
corrected, a `tax_rate` updated, a restaurant that changed its registered
address: each would silently rewrite a document already handed to a diner and
possibly already filed with a return. A record that changes is not a record.
Two tests hold this: the menu changing underneath an issued invoice, and the
supplier changing its own details.

⚠️ **THE NUMBER IS A COMPLIANCE ARTEFACT, NOT AN ID.** Consecutive, unique
within a financial year, per supplier — so it restarts at 1 each 1 April, each
restaurant has its own series, and **a gap is a defect somebody has to explain**.
The application proposes `max + 1`, which two concurrent completions read
identically; `uq_invoice_series` is what makes the second one lose, and the
retry then reads a maximum that includes the winner's. So allocation is a loop,
and the loop is the correctness argument. The migration test asserts the
constraint **as behaviour** — a second insert fails — because a constraint
present in the migration file and absent from the database is exactly what a
name-matching test would miss.

⚠️ **THE RETRY USES A SAVEPOINT, NOT `db.rollback()`.** Issuing shares the
transaction that completed the order, so a bare rollback on a series collision
would have thrown away the completion too — silently un-completing a delivered
order to protect a document.

⚠️ **CGST AND SGST, NEVER IGST.** Restaurant service is supplied where the food
is served, so supplier and place of supply share a state by construction and the
supply is always intra-state. There is deliberately **no `igst_paise` column**:
an unreachable branch invites somebody to make it reachable. An odd number of
paise cannot be halved, so CGST takes the extra one — arbitrary but fixed, and
`cgst + sgst == tax` holds exactly for every input.

⚠️ **A FAILURE TO ISSUE NEVER UN-COMPLETES AN ORDER.** The food was delivered.
That is a fact about the world, and refusing to record it because a document
could not be numbered would be the tail wagging the dog.

### ⚠️ Two documents, and only one of them is a tax invoice

A tax invoice may be issued only by a registered supplier carrying a GSTIN,
legal name and registered address — **all three**, because an incomplete tax
invoice is not a lesser document, it is one a recipient cannot rely on. So:

| | |
|---|---|
| the restaurant has all three | a numbered **Tax Invoice**, stored |
| it does not | an **Order Receipt**, derived, unnumbered |

The receipt carries the same figures, drops the GSTIN row and the HSN/SAC
column entirely, shows one "Tax" line instead of two halves, and says plainly:
*"this restaurant has not supplied a GSTIN to NOKVO Dine. If you need a tax
invoice, ask the restaurant directly."* Printing "Tax Invoice" over a blank
GSTIN would be a false document — worse than no document.

⚠️ **Orders completed before this shipped get a receipt too.** Retro-issuing
would either backdate documents into a financial period that may already be
filed, or number them into the current series with a supply date months earlier.

⚠️ **`gstin` IS VALIDATED ON ITS CHECK DIGIT, NOT ITS SHAPE.** A GSTIN carries
its own checksum, so a transposed pair does not produce an invalid number — it
produces a **different valid one, naming a real taxpayer** who has no idea their
registration is on somebody's dinner bill. Refused, never corrected. The
validator is the write boundary; `issue` trusts what it is given.

⚠️ **Per-item HSN is the exception, not the rule.** A restaurant meal is a
*service* — one SAC (996331) covers the whole supply. HSN belongs to goods sold
as bought: a sealed bottle, a packaged snack. The column exists for that case and
is null almost always.

### ⚠️ Delivery is not taxed today, and this feature did not change it

`app/cart/service.py:165` applies `tax_rate` to the **subtotal only** —
`total = subtotal + tax + delivery` — so a delivery charge carries no GST. Under
GST a restaurant's own delivery charge is normally part of a composite supply
and attracts the same rate.

**Nothing here restates it.** The invoice renders what was charged. Changing
that formula changes what diners are billed, which is a pricing and legal
decision rather than a rendering one — so it is written down here to be decided
rather than left to drift.

### The pages

`/h/<token>` lists the orders, newest first, each labelled **Invoice** or
**Receipt** according to what actually exists. `/h/<token>/document/<code>` is
the document, and **`window.print()` is the download** — no PDF library enters
the backend, both mobile platforms offer "Save as PDF" from the system print
sheet, and a server-side renderer would add fonts, a layout engine and an attack
surface for one page.

⚠️ **The print colours are one rule, not `print:text-black` on every element.**
The page renders in the viewer's theme and in dark mode the ink is near-white;
browsers do not print background colours by default, so a single element whose
print colour was forgotten prints white on white and simply is not there. On a
tax invoice that could be the GSTIN or a line item. `.dine-document` forces the
whole subtree, so the failure cannot be one missed class.

Both pages wear the `/dine` identity rather than the console's, deliberately:
the diner has just been talking to the bot, and landing in a different visual
world on a link that opens their whole order history is the wrong moment to look
like somebody else. `noindex`, because the URL carries a credential.

### Verification

**2,439 passing, 21 skipped** (up from 2,366). New: `tests/platform_bot/` (11),
`tests/invoicing/` (42, including the migration round-trip), and
`tests/api/test_history.py` (15).

Driven end to end against a local Postgres: the full migration chain, two
completed orders — one at a registered supplier, one not — and the signed Meta
webhook. The platform branch fired, built a real Graph send, and Meta refused it
with **131030, recipient not in allowed list**, which is the test number's
allow-list doing exactly what `app/identity/sender.py` documents; the failure
was caught and logged rather than escaping. Both documents rendered and
reconciled (`taxable + tax + delivery == total`), the receipt correctly dropped
the number, GSTIN row and HSN column, and the expired-link page was checked.

⚠️ The Azure test database `nokvo-dine-pg-test` is **unreachable from this
machine** — port 5432 times out, most likely an expired firewall rule.
⚠️ `app/chat/dispatcher.py` reads `AZURE_AI_ENDPOINT` from `os.environ`, not
from pydantic settings, so a local `uvicorn` needs `.env` exported into the
process or the assistant fails with "unavailable".

---

## 66. Observability, and production on DigitalOcean (2026-09-01)

Sixty-five sections of product existed and **none of it could be watched**. No
Dockerfile, no CI, no logging configuration, no metrics, no error tracking — and
`start.sh` still launched the stdlib demo §65 retired. Before this holds real
restaurants' orders, money and tax invoices, it has to be possible to tell from
outside whether it is working.

### ⚠️ `/health` lied, and everything else was built on it

`app/main.py` returned `{"status": "ok"}` unconditionally. It touched no
database, checked no loop, and answered 200 with Postgres unreachable and every
order failing. An uptime monitor pointed at it reported green straight through
an outage.

Two endpoints now, because they answer different questions:

- **`/health`** — liveness, no I/O, "the process is up". Still exactly that
  cheap: ⚠️ **a liveness probe that can block restarts healthy containers**, and
  a container that restart-loops during a database incident turns one outage
  into two. It is what Docker's `HEALTHCHECK` uses.
- **`/ready`** — the endpoint allowed to say no. `SELECT 1` on a 2-second
  timeout, every loop's heartbeat freshness, and whether `SECRET_KEY` is
  ephemeral. 503 with a per-check body, because "not ready" is not actionable
  and `"database": "unavailable: OSError"` is. **This is what UptimeRobot and
  the deploy script watch.**

⚠️ **An ephemeral `SECRET_KEY` is now a readiness failure, not a startup
warning.** It was a warning when the only casualty was a console session. It now
signs rider links, tracking links and §65's order-history links — so an
ephemeral key means every link this product hands out dies at the next restart
and verifies on no other worker. That is a broken deployment.

### ⚠️ Nine loops die silently, and that was the architecture's real hole

The relay, taste projector, notifier, SLA sweeper, onboarding reconciler,
catalog syncer, delivery dispatcher, rider notifier and wallet warner all run
inside the API process, each started in a `try/except` that logs and continues.
**If the notifier's task dies, orders are still accepted, kitchens still see
them, and no diner is ever told anything again** — while the process stays up,
the port stays open, and every signal that existed before today says fine.

Not a crash. A silence. So:

- each loop stamps `beat()` in a **`finally`** — ⚠️ **a tick that raised still
  counts as alive**, because the heartbeat answers "is this running", not "is it
  succeeding"; `nokvo_loop_errors_total` is what says it is unhappy, and
  conflating the two would hide a dead loop behind a healthy error rate;
- `register_loop()` runs **before** the task exists, so ⚠️ **a loop that dies on
  its first tick is a stale timestamp rather than an absent metric** — an alert
  cannot fire on a series that was never created;
- the interval is published as its own gauge, so **one** alert rule
  (`time() - heartbeat > 3 * interval`) covers all nine instead of nine
  hardcoded thresholds drifting from the code;
- ⚠️ **three intervals, not one.** The backoff loops sleep up to 30s when idle,
  and a check that flapped on ordinary quiet would be muted within a week.

### ⚠️ Two loops were not safe to run twice

Every other loop already guarded itself — `pg_try_advisory_xact_lock` in the
relay, sweeper, dispatcher and wallet warner; `SKIP LOCKED` in the notifier and
rider notifier. **`catalog_syncer` and `onboarding_reconciler` had nothing.**
Harmless with exactly one process; on a second worker that is every menu change
pushed to Meta twice and every signup polled twice. Both now take an advisory
lock before any work. This is what makes `--workers 2` safe, and it had to be
fixed before the deployment, not after.

### Structured logging, and why redaction is in the pipeline

Nothing configured logging: 85 `getLogger` calls, and `main.py` never called
`basicConfig`. The app's loggers inherited uvicorn's handlers by luck.

structlog now renders JSON to stdout, and ⚠️ **the 85 call sites did not
change** — `ProcessorFormatter`'s `foreign_pre_chain` routes stdlib records
through the same processors, so every `log.warning(...)` already written became
structured output for free.

⚠️ **REDACTION IS A PROCESSOR, NOT A CONVENTION**, and this is the most
important line in the section. `app/api/history.py` already stated the rule this
codebase holds itself to — *"a phone number in a log file is the personal data
this route exists to protect"* — and it was enforced by hand, one call site at a
time. Logs now leave the box and are indexed and retained, so "somebody
remembered" became a bad bet across 85 sites and everything written after today.

Three details that decide whether it actually works:

- ⚠️ **It scans values, not only key names.** The existing sites interpolate —
  `"could not reach %s"` — so key-based redaction alone would ship the number in
  the text of the line it just redacted the field of.
- ⚠️ **`format_exc_info` runs BEFORE redaction.** `exc_info` arrives as live
  objects; a redactor running first walks straight past the number inside a
  `ValueError`, in exactly the kind of line somebody pastes into a chat.
- ⚠️ **It is a stable salted hash, not deletion.** `<redacted>` makes a log
  useless for the thing logs are for. `ph_4f7e70` is followable across lines,
  identical whether it came from a field or from free text, different in every
  deployment, and reveals nothing.

Over-redacting is its own failure: `phone_number_id` is Meta's opaque routing id
that every debugging session needs, and hashing it because the key contains
"phone" would ruin the logs in the exact incident they were collected for. Hence
`SAFE_KEYS`.

⚠️ **Route templates, never paths**, in both metrics and logs — this application
puts bearer credentials in URLs. Labelling by path would put a live
order-history token into Prometheus *and* create one time series per request.
`uvicorn.access` is silenced for the same reason.

### Sentry, bounded

⚠️ **5,000 events a month is about ninety minutes of a loop failing on every
tick.** A loop ticking every 5s that raises each time is 720 events an hour. So
`event_level=None` (the default ships every `log.error` as an event, and this
codebase logs errors deliberately and often), `traces_sample_rate=0.05`,
`send_default_pii=False`, and **one report per loop per hour**. Sentry's
`before_send` calls the same `redact` the logs use — one definition, two
consumers, so they cannot drift and let the looser one decide.

### ⚠️ Token accounting was impossible until the dispatcher changed

`app/chat/dispatcher.py` sent `{"messages": ..., "stream": True}` with **no
`stream_options`**. A streaming completion returns no usage block unless you ask
for `{"include_usage": true}` — so "log token usage" without that change records
nulls forever *and looks like it is working*. The usage arrives as a final chunk
whose `choices` is empty, which a parser looking only inside `choices` walks
straight past.

`llm_calls` holds model, deployment, intent, source, both latencies, tokens,
status and `fell_back`. ⚠️ **No message content, ever** — not the prompt, not
the reply, not a sample. Everything the table is for is answerable from counts
and durations, and on `/dine` those words are a diner's food preferences and
sometimes their address. ⚠️ **And no `wa_id`**: cost analysis works over
`(model, intent, day)`; attributing spend to a named person is a different
product with different consent, and the column that would enable it is absent.

Null tokens mean "not reported", never zero — summing zeros for pre-change calls
would understate a month's spend while looking complete. Rows are written after
the reply and never block it, and the table is **orphaned rather than cascaded**
when a restaurant is deleted, because a month's model spend is a fact about what
NOKVO paid.

### The droplet

```
Caddy :443 ──┬── /api/*  → api  (uvicorn, 2 workers)
             └── /*      → web  (next standalone)
             (loopback)  prometheus · grafana · loki · promtail
                     └── VPC → DO Managed Postgres 16 + pgvector
                     └── Spaces + CDN · Azure AI (unchanged)
```

⚠️ **One origin is a requirement, not a preference.** §57 recorded it: `/r/`,
`/t/` and `/h/` call `/api` from the browser, and a separate frontend host
reintroduces the CORS and cookie problems that already cost this project time.

⚠️ **`/metrics` is not routed by Caddy, and that omission IS its access
control.** It is unauthenticated by design — a probe needing a session cannot
report that sessions are broken — so what keeps it private is being unreachable
from outside. It also sits on a separate Docker network from `web`, so nothing
serving a browser can reach the observability stack. Prometheus, Grafana and
Loki bind to `127.0.0.1` and are reached over an SSH tunnel.

⚠️ **`PYTHONUNBUFFERED` is load-bearing, not hygiene.** stdout is the log
transport; a buffered stream means the lines describing a crash are still in the
buffer when the process dies.

⚠️ **Migrations run once, from a one-shot container, before anything starts** —
never from the app containers, where two workers would race `alembic upgrade
head` against one database. `deploy.sh` then polls `/ready`, not `/health`,
because `/health` answers 200 the instant uvicorn binds and would call a deploy
successful with the database unreachable.

⚠️ **`NEXT_PUBLIC_*` is baked into the bundle at build time.** Setting it in
compose alone silently does nothing; changing the image host needs a rebuild.

Images move to Spaces through the seam `app/core/storage.py` promised in its own
docstring. ⚠️ **Both backends are live at once** — Spaces when `SPACES_*` is set,
Azure otherwise — so existing `image_url` rows keep resolving while new uploads
land in Spaces, and the cutover is not a flag day.

### Verification

**2,472 passing, 21 skipped** (up from 2,439), including `tests/observability/`
(33): a phone number, address, GSTIN, JWT or opaque token does not survive the
pipeline in a field, in free text, or inside an exception; operational fields
survive; `/ready` reports a dead database, a stalled loop and an ephemeral key,
and stays green inside a loop's interval; `/health` opens no session; the
dispatcher asks for usage and the usage chunk is parsed; the row holds no
message content and no diner identity; a database failure does not fail a reply.

Driven end to end in Docker against a local Postgres: the full migration chain
including `llm_calls`; all nine loops registering their intervals; JSON logs
including uvicorn's own; `/ready` going 503 with `"database": "unavailable"`
when Postgres was stopped and recovering when it returned; `/health` staying 200
throughout; and a forged history token in a request URL appearing **zero times**
in any log line.

⚠️ **Still true and worth knowing.** `app/chat/dispatcher.py` and
`app/taste/build.py` read `AZURE_AI_ENDPOINT` / `AZURE_AI_API_KEY` from
`os.environ` directly, contradicting `app/core/config.py`'s docstring that
"nothing outside this module touches os.environ". They must therefore be in the
container's real environment — which `env_file` provides — and a deployment that
sets them only in a settings file will start fine and answer every diner with
"the assistant is unavailable".

### ⚠️ Run on a tunnel first, and what it did and did not prove

`docker-compose.tunnel.yml` runs the production stack behind ngrok. It needs an
override or it does not come up at all, and both failures look like something
else — verified, not assumed:

  * `{$DOMAIN}` as a site address turns on Caddy's automatic HTTPS, so it asks
    Let's Encrypt for a certificate the moment it starts. Behind a tunnel the
    domain does not resolve to that host and the challenge cannot complete.
    ⚠️ **Let's Encrypt rate-limits failed validations** — five per hostname per
    hour — so pointing a laptop at your REAL domain can lock you out of issuing
    a certificate for it on the day you deploy.
  * Port 80 answers **308**, redirecting to `https://<domain>`, so a tunnel
    forwarding to it sends every visitor to a hostname that is not the tunnel.

`DOMAIN=":80"` is Caddy's own "HTTP, any host, no ACME" and fixes both.

**What the run proved** (2026-09-01, all seven containers): the full migration
chain against Postgres with pgvector; Caddy routing `/api` and `/` on one
origin with `/metrics` correctly **404 through the proxy** while Prometheus
scraped it internally; Meta's verification handshake returning the challenge,
an unsigned payload refused **403**, a signed one accepted and routed to the
platform bot; all nine loop heartbeats inside their intervals and six alert
rules loaded; Loki queryable from Grafana; the marketplace and the assistant
working over real TLS; and `llm_calls` recording 570 prompt / 88 completion
tokens with both latencies — the `stream_options` change proven in production
shape.

**What it cannot prove, and stays untested until a real droplet**: certificate
issuance and renewal, HSTS (only sent over HTTPS), DNS, the firewall, Managed
Postgres over the VPC, Spaces and its CDN, and the memory ceiling.
⚠️ **`COOKIE_SECURE` especially** — a tunnel terminates TLS and forwards plain
HTTP, so it must be `false` there and `true` in production. A tunnel run cannot
validate the production value, which is exactly why it is now in the template.

### ⚠️ A wamid base64-encodes the diner's phone number

The most valuable thing the run surfaced. WhatsApp message ids look opaque and
are not:

    wamid.HBgMOTE5ODc2NTAwMDExFQIAEhgg...
      ->  b'\x1c\x18\x0c919876500011\x15\x02\x00...'

Every "processed message" and "dropped message" line the webhook writes was
therefore carrying a diner's number **in a form no phone-number regex could ever
match, because in that form there are no digits to match**. It is caught only
because `_OPAQUE` redacts long opaque runs — a rule added for the rider and
tracking links, which turns out to have been load-bearing for a completely
different reason.

The wamid stays useful after redaction: the fingerprint is stable, so "did this
message arrive twice" — the only question a wamid is asked in this system — is
still answerable from the logs.

**Two settings were also missing from the template entirely**: `COOKIE_SECURE`
(defaults `false`, so production would have shipped a session cookie without the
Secure flag) and `CORS_ORIGINS` (defaults to `["http://localhost:3000"]`, so a
development host would have been allow-listed against production). Both are
invisible failures — nothing errors, nothing logs.

The full key inventory is `.env.production.example`, grouped by whether the
system runs without it.

⚠️ **`.gitignore` needed a second negation for it to exist at all.** The rule
there is `.env.*` — deliberately broad, because §-history records `.env.bak`
carrying a live WhatsApp token being committed on 2026-08-18 while its own first
line claimed it was gitignored. That pattern also swallowed the key inventory,
so a repository would have shipped with the list of required secrets living only
in somebody's head. The negation is safe only while every value in the file is
blank, and that is stated beside it.


---

## 67. A dish could not be withdrawn once it was in a cart (2026-09-01)

Found from the outside: deleting a restaurant on the tunnel deployment returned
a 500. The cause was one foreign key, and the restaurant was the *smaller* half
of the problem.

`cart_items.menu_item_id` was `ON DELETE RESTRICT`. Every other reference onto
`menu_items` had been reasoned about; this one had not:

| | |
|---|---|
| `order_items` | SET NULL — an order is a bill, the line outlives the dish |
| `catalog_products` | SET NULL |
| `menu_item_taste_edges` | CASCADE |
| `menu_option_groups` | CASCADE |
| **`cart_items`** | **RESTRICT** ← blocked everything |

⚠️ **SO A RESTAURANT COULD NOT DELETE ITS OWN DISH THE MOMENT ANY DINER PUT IT
IN A CART.** That is a daily operation, and it failed as a
`ForeignKeyViolationError` surfacing as a 500 with nothing on the console saying
why — the owner would see a dish that simply refuses to go. Deleting a
restaurant hit the same wall one level up, because it cascades to its menu, and
that is how it was noticed at all.

⚠️ **CASCADE, NOT SET NULL, AND THE ASYMMETRY WITH `order_items` IS THE POINT.**
An order line is a historical record carrying its own snapshotted name and
price, so it must survive the dish being withdrawn. A cart line is live working
state with no such claim, and one pointing at a dish that no longer exists can
never be checked out — keeping it preserves nothing and blocks everything. SET
NULL was not available regardless: the column is NOT NULL and `uq_cart_line` is
`(cart_id, menu_item_id, variant_key)`, so a null would break the constraint
that stops one dish appearing twice in a cart.

A diner whose cart held a withdrawn dish now loses that line rather than the
restaurant losing the ability to withdraw it. Totals recompute from what
remains, so the visible effect is the line going away — which is the truth.

⚠️ **The regression test reads the column back with SQL, not through the ORM.**
`SET NULL` happens in the engine, and the session still holds the row as it was
before the delete — an ORM read asserts against the identity map and passes even
with the constraint removed entirely.

Two tests pin both halves: a dish can be withdrawn while it sits in a cart, and
an order placed from that same cart keeps its line with its name and price
intact. **2,477 passing, 21 skipped.**

⚠️ **One thing this exposed about §66's logging.** The traceback that would have
explained the 500 was cut off in Loki: `MAX_STRING = 2_000` in
`app/core/redaction.py` truncates long strings, and a traceback's useful end —
the exception type and message — is exactly what falls off. The diagnosis had to
be reproduced locally instead. Worth revisiting: truncating a traceback from the
tail throws away the answer and keeps the frames.


---

## 68. The bot stopped using WhatsApp Flows (2026-09-02)

Reported as "the bot isn't using the flows when it's supposed to". It was two
faults with one shape: **provisioning was one-shot, and the fallback was
silent.**

### ⚠️ A live account was never looked at again

`OnboardingService.activate()` provisions the cart, customize and tracking flows
once, best-effort — each `_provision_*` catches its own exception, logs a
warning and returns, so that a flow which will not build can never stop a
restaurant going live. **That trade is right and it stays.**

What was missing is the other half. `POLLED` is
`(link_sent, awaiting_meta)`, so `OnboardingReconciler` never revisits a LIVE
account. An id that came back null therefore stayed null **forever** — no retry,
no repair path, no console surface. The Meta call that failed and the symptom
somebody notices are separated by weeks.

`OnboardingService.repair_flows()` now provisions whatever a live account is
missing, and the reconciler calls it every tick. Idempotent by construction:
each `_provision_*` returns immediately when its id is set, so it is safe to
call forever.

⚠️ **Two bugs in that repair, both caught by its own tests rather than by
review.**

  * The repair sat *after* `if not rows: return 0` — the early exit for "nothing
    is mid-onboarding", which is the steady state of every healthy deployment
    and **precisely when a months-old provisioning failure needs fixing**. The
    repair was unreachable in the only situation it existed for.
  * The backoff stamp was committed only on success, so a WABA that genuinely
    cannot hold flows left `polled_at` unwritten and was retried on the very
    next tick. `polled_at` is now stamped before the attempt and committed
    either way — **the backoff has to cost the same whether it worked or not**,
    or a repair becomes a rate-limit.

⚠️ **`REPAIR_INTERVAL` is an hour, not `MIN_INTERVAL`'s twenty seconds**, and
the difference is the point. A restaurant sits watching an onboarding finish;
nobody waits on a repair, because the tenant is already live and already taking
orders through the button cart. Reusing twenty seconds meant ~4,300 Meta calls a
day against a WABA that would never succeed — which would eventually cost the
tenants who *can* be repaired. Verified live: it retried at 30s before this
change.

### ⚠️ The fallback was correct and silent, which made it unfindable

`CartFlow.offer()` returns `None` for four different reasons — no flow id, an
empty cart, more lines than `MAX_LINES`, or a failed send — and the caller drops
to the button cart. Every one of those is the right behaviour. Doing it without
saying which meant "the bot stopped using flows" had four candidate causes and
no way to tell them apart, and exactly one of them is a fault.

Each reason is now named in a log line and counted as
`nokvo_flow_skips_total{flow,reason}`, through one helper so the reasons stay a
closed set. `nokvo_flows_missing{flow}` counts live tenants with a null id — set
even when zero, so "nobody is missing a flow" is a value rather than an absent
series — and `FlowsNotProvisioned` alerts after two hours, which the hourly
repair clears unless the WABA genuinely cannot hold flows.

### ⚠️ A third cause, which looks like the others and is not

The tracker is the only flow with a data-exchange endpoint, and
`_tracking_endpoint()` returns None unless **both** `PUBLIC_BASE_URL` and
`DELIVERY_CALLBACK_TOKEN` are set — Meta validates `data_api_version` against a
registered URI and refuses the JSON otherwise. A deployment missing either has a
permanently null `tracking_flow_id` while the cart and customize flows work
fine, which presents as "flows work except the tracker" rather than as a
provisioning failure. `DELIVERY_CALLBACK_TOKEN` sits under "only when that
feature is on" in `.env.production.example`; it is also required for the
tracker, and that is now stated in the test that pins it.

### Verification

`tests/channels/test_flow_repair.py` (11): every flow repaired; only the missing
ones touched and an existing id never repointed, because repointing one that
live diners are mid-conversation with is worse than the gap; no API call when
nothing is missing; a Meta failure leaving the account live and usable; ⚠️ **a
validation error not storing the id** — Meta answers 200 with the problem in the
body, and a flow that never renders is strictly worse than the button cart it
replaced; an unreadable grant skipped; the endpoint case; the reconciler
repairing unprompted; and the backoff holding across ticks.

Driven on the tunnel deployment: a live account inserted with three null flow
ids was picked up by the reconciler within one tick, `polled_at` stamped, and
`nokvo_flows_missing` went to 1 for all three flows — the visibility that was
missing. **2,488 passing, 21 skipped.**


---

## 69. Development cannot touch production (2026-09-02)

Until now **nothing in this application knew which environment it was**.
`sentry_environment` was a label nothing read. So the failure below was one line
in a file people copy:

    DATABASE_URL=...production...

A laptop with that line does not read from production — it **acts on it**.
`app/main.py` starts nine loops unconditionally, and within seconds of `uvicorn`
starting: the SLA sweeper auto-cancels orders restaurants have not acknowledged,
the notifier sends WhatsApp messages to real diners, the delivery dispatcher
books couriers and spends the wallet, the wallet warner messages real owners.
Silently, with no error, because there was nothing to raise one.

Two environments — `development` and `production` — and two guards.

### ⚠️ The database says what it is, and the process must agree

A convention ("always set ENVIRONMENT correctly") fails exactly when somebody is
in a hurry, which is when this mistake gets made. So the answer lives where
copying a file cannot reach it: a one-row `deployment` table inside the database.

    empty database   -> the first process to boot CLAIMS it, writing its own
                        environment. No manual step; a migration cannot know
                        which environment it is being run against.
    stamped database -> every later boot must AGREE, or refuse to start.

⚠️ **Refuses rather than warns, and refuses BEFORE `lifespan` starts a single
loop** — the only moment at which refusing still costs nothing. A warning is
what gets scrolled past at 2am.

⚠️ **There is deliberately no environment variable that skips it.** An override
settable in `.env` puts the guard back inside the file that gets copied, which
is the failure. Re-stamping is `python -m app.deployment --claim production`, a
command somebody runs having read why. A test asserts no such setting exists,
because adding one is a reasonable-looking thing to do.

⚠️ **A missing table reads as unclaimed**, so the deploy that introduces this
check does not become an outage on a database migrated before it.

### ⚠️ A laptop cannot message a real diner

Tenant credentials come from the **database**, so a developer working against a
restored dump holds the real ones — a separate Meta test number is not
protection. In non-production, an outbound message to a number outside
`DEV_ALLOWED_RECIPIENTS` is logged in full and dropped at the channel.

⚠️ **The guard is at the channel, not the call sites.** Outbound WhatsApp is
reached from the notifier, the rider notifier, the wallet warner, the webhook
reply path, sign-in codes and the platform bot — six paths today and more later.
It lives where they all converge, the moment before the HTTP call.

⚠️ **Production short-circuits before reading the list**, so an empty
`DEV_ALLOWED_RECIPIENTS` can never mean "message nobody" on the deployment that
must message everybody. ⚠️ **Compared on digits**, so a number written with a
`+` does not silently fail open — a guard people believe in and that does not
hold is worse than none. ⚠️ **Returns cleanly rather than raising**, because the
notifier treats a raise as a delivery failure and would retry forever.

### ⚠️ The truncation bug, fixed on its second offence

§67 recorded that `MAX_STRING` truncated tracebacks from the tail — keeping the
frames and discarding the exception. It then hid **this feature's own refusal
message**: the first live test printed a JSON-escaped, elided traceback instead
of the text above. Two fixes: strings now keep head *and* tail with the middle
elided, and the deployment refusal is `print`ed to stderr rather than routed
through the log pipeline at all — it is the one message that must be readable by
somebody who has just made a dangerous mistake.

### Verified live

Against the running deployment, database stamped `production`:

    production process -> production database   /ready 200
    development process -> production database  REFUSING TO START, exits
    dev  -> your number        SENT
    dev  -> a real diner       BLOCKED, logged
    prod -> a real diner       SENT

`tests/deployment/test_environment.py` (13) covers both directions of mismatch,
the claim-on-first-boot, the missing table, the explicit re-stamp, the absence
of a skip setting, and the allow-list including formatting.

⚠️ **`tests/channels/` stands the outbound guard down explicitly**, with a
comment saying so. That suite tests wire format; without it every send test
would have asserted against a message correctly never sent, and passed for the
wrong reason the day a payload broke.

**2,501 passing, 21 skipped.** `.env.development.example` and
`.env.production.example` are both tracked; the real `.env` files stay ignored.

---

## 70. Security, DDoS, CI/CD, and dine.nokvo.org (2026-09-02)

The product was built and observable; it had never been attacked, deployed by a
pipeline, or reachable at a real domain.

### ⚠️ The rate limiter counted every diner as one diner

`app/core/ratelimit.py:client_key` read `request.client.host` — which behind a
reverse proxy in Docker is **the proxy's container address, identical for every
request on the platform**. The per-client `SlidingWindow` was therefore a global
one: a single abuser spent the whole allowance and **every honest diner got
429**. A limiter that lets one person deny service to everyone is worse than
none, because it looks like a control.

The original comment anticipated "everyone behind one proxy shares a bucket" and
judged it the right way round to be wrong. It *was* right, on an ingress that
overwrote the header for us. It stopped being right the moment our own Caddy
became the only thing in front, and nothing re-read the comment when that
changed.

Three parts to the fix, and each is load-bearing:

- ⚠️ **`X-Forwarded-For` is walked right-to-left, skipping trusted hops** — not
  "the first entry" and not "the last". The first is what the *client* sent and
  is forgeable outright; the last is our own proxy, identical for everybody.
  Both are wrong in opposite directions. The real client is the rightmost
  address that is not ours. **My first attempt read the last entry and the
  existing test caught it.**
- ⚠️ **`CF-Connecting-IP` wins**, because behind Cloudflare the last forwarded
  hop is a *Cloudflare edge address* shared by thousands of unrelated visitors —
  reading it would reproduce the same bug with a bigger denominator.
- ⚠️ **The header is believed only from a trusted socket** (`trusted_proxy_cidrs`
  plus Caddy's `trusted_proxies`). Believing it from anywhere lets a caller name
  a fresh bucket per request: not a weaker limit, none at all.

Counters moved to **Redis**, because in-memory ones are per worker — two workers
meant double every configured limit, and every deploy handed a sustained abuser
a fresh allowance. ⚠️ **Redis failure admits the request rather than refusing
it**: a limiter outage must not become an ordering outage, and the in-memory
window still runs underneath as a backstop.

### ⚠️ A rate limit does not bound a bill

`/api/chat` is unauthenticated by design (§31) and spends real Azure tokens per
call. The existing ceiling was 600 calls an hour — an unremarkable traffic graph
attached to an invoice nobody authorised. `app/core/limits.py` adds a **rolling
24-hour token cap** read from `llm_calls` (§66), so the cap *is* the accounting
and cannot disagree with it.

Rolling rather than calendar-day: a midnight reset hands an attacker a fresh
budget at a time they can predict. ⚠️ **Checked after the search, not before**,
so a diner who arrives at the ceiling still gets kitchens — they lose the prose,
not the product. ⚠️ **Cached and fails open**, because this runs on the busiest
unauthenticated path and a database hiccup must not silence the platform.

### ⚠️ Real credentials were still tracked in git

`.env.bak` — the file §-history records as committed on 2026-08-18 while its own
first line claimed it was gitignored — was **still in `git ls-files` on
2026-09-02**, sixty README sections later, because nothing ever looked.

Verified rather than assumed: the repository is **private** (`404`
unauthenticated), and the committed `WHATSAPP_APP_SECRET` was **empty**
(`e3b0c442…` is the SHA-256 of the empty string), so the webhook signing secret
never left. The access and verify tokens in it are stale, from the older app.
The `QWEN_API_KEY` should be rotated regardless.

Untracked, and `tests/security/test_repo_hygiene.py` now asserts it — including
that the three tracked `.env.*.example` templates hold no values, which is the
property that makes their `.gitignore` negations safe.

### The edge, and why the firewall is the real control

⚠️ **Nothing written in Python stops a volumetric attack.** 4 GB saturates long
before application logic runs, and DigitalOcean's answer to a flood is to
null-route the droplet.

    Cloudflare (proxied, WAF)  ->  only CF ranges may reach :443
                                   droplet s-2vcpu-4gb blr1
                                   caddy -> api / web · redis · observability
                                     └── VPC → nokvo_prod

⚠️ **Cloudflare without origin lockdown is a front door with the back door
open.** A droplet's IP leaks through certificate transparency logs, old DNS
records and any outbound request it makes — so the DO firewall admits 443/80
from Cloudflare's published ranges *only*, and 22 from one address. **Verified:
both ports time out from this machine while SSH works.**

Port 80 stays open to Cloudflare deliberately — Caddy needs it for the ACME
HTTP-01 challenge, and closing it makes TLS issuance fail in a way that reads
like a DNS problem.

⚠️ **Cloudflare's TLS mode must be Full (strict).** "Flexible" makes Cloudflare
speak plaintext to the origin: the browser shows a padlock while the last hop is
unencrypted, which is worse than no TLS because it is invisible.

Also: **ufw inside the DO firewall**, belt and braces — a DO firewall detached
by a console misclick would otherwise expose everything. Redis and the app
containers publish **no host ports at all**; Grafana, Prometheus and Loki bind
`127.0.0.1` and are reached over an SSH tunnel.

### Three things that failed silently while looking fine

⚠️ **cloud-init rejected the whole file over one emoji.** A `⚠️` in a comment
produced `unacceptable character #x009a`, the document failed to parse, and
**nothing ran** — no Docker, no deploy user, no firewall — while `cloud-init
status` still reported `done`. A total failure that reports success. The file is
now pure ASCII and a check asserts it.

⚠️ **`groups: [docker]` on a cloud-init user fails**, because users are created
before `runcmd` installs Docker. The group is added by `usermod` afterwards.

⚠️ **Compose has two different env files and confusing them is silent.** `.env`
in the project directory feeds `${VAR}` interpolation in the YAML;
`env_file:` sets a container's environment. The first was missing, so every
`docker compose` command on the droplet failed with `GRAFANA_ADMIN_PASSWORD is
missing a value` — which would have failed the deploy identically.

### CI/CD

`ci.yml` runs the suite, `tsc`, the Next build and both Docker builds on every
push and PR. `deploy.yml` fires on `workflow_run` — ⚠️ **not a `needs:`, which
can be re-run alone from the Actions UI and would let a red suite ship.**

⚠️ **The runner rsyncs the code; the droplet never pulls.** Making the droplet
fetch would put a GitHub credential on a public-facing box, so a compromised
droplet could read the source. It holds no repository access at all.
⚠️ **Host keys are pinned**, not `StrictHostKeyChecking=no` — accepting whatever
answers makes the deploy trust a man in the middle on the workflow that then
hands it the code to run. ⚠️ **The deploy user has no sudo**: what a compromised
workflow can do is bounded to `docker compose` in one directory.

⚠️ **Rollback restarts the previous images but does NOT revert the migration.**
Downgrades exist for a developer's local database; running one against live rows
drops columns with data in them. Schema changes must therefore stay
backward-compatible with the release before them.

**2,519 passing, 21 skipped.** `tests/security/` (18) covers two clients getting
two buckets, one abuser not 429-ing another, the Cloudflare header winning, a
spoofed header from an untrusted socket being ignored, the forged-prefix case,
the spend cap in both directions, and repository hygiene.

### ⚠️ The edge was dropped, and the firewall reopened

Cloudflare's free tier requires moving the **whole zone**, and `nokvo.org`
carries live Google Workspace email, an SPF record, a verification token and two
Azure Static Web Apps. Moving all of that to gain DDoS absorption for one
subdomain was the wrong trade, so DNS stayed at the registrar and a single A
record points `dine.nokvo.org` at the droplet.

⚠️ **`doctl compute domain create --ip-address` POINTS THE ROOT AT THE DROPLET.**
Creating the DO zone as a fallback silently added `A @ -> 206.189.133.47`, which
on a nameserver switch would have hijacked the main site. Removed, and the zone
mirrored from the live records so it is safe if ever used — but the lesson is
that a zone created by a flag is not a zone anybody reviewed.

The firewall is now `80/443` open to the world and `22` to one address. That is
a real reduction: **nothing absorbs a volumetric flood any more**, and DO's
answer to one is to null-route the droplet. What remains is Caddy's body cap and
timeouts, the Redis-backed limiter, the spend cap, ufw and fail2ban — all of
which handle abusive *clients* and none of which handle *volume*.

### ⚠️ Two `header` directives setting one field do not override

The token pages — `/r/`, `/t/`, `/h/`, whose URLs *are* bearer credentials —
were specified to send `Referrer-Policy: no-referrer`. They were serving
`strict-origin-when-cross-origin` instead, because a matcher-scoped `header`
does not reliably beat a global `header` block setting the same field, in either
file order, and moving it inside a `handle` did not help either — `handle` is
terminal, so a later directive never runs.

The fix is **two mutually exclusive matchers**, so exactly one can apply and
there is nothing to lose a race. ⚠️ **Caught only by reading the live response
headers.** The config validated, deployed and looked right at every step.

### ⚠️ SSH-based deploys could not work, and the fix removed things

The first `deploy.yml` rsynced from a GitHub-hosted runner and timed out on port
22 — which is admitted from **one** address. GitHub Actions publishes **7,251 IP
ranges**, so allow-listing them is not merely tedious, it exceeds what a
DigitalOcean firewall can hold. The real choice was: open 22 to the internet, or
stop needing it.

A **self-hosted runner on the droplet** polls GitHub outbound. Port 22 stays
closed to everyone but the operator, and `DEPLOY_KEY`, `DEPLOY_HOST`,
`DEPLOY_USER` and `DEPLOY_KNOWN_HOSTS` were **deleted** — there is no private
key in GitHub secrets any more, because there is no SSH connection to make. The
security improvement came from subtraction.

⚠️ **CI caught a real bug on its very first run**, and one that had been latent
for the whole of development: `tsc --noEmit` ran *before* `next build`, so
`LayoutProps` and the `*.png` module shims — generated into gitignored files —
did not exist. It passed locally only because `.next` was lying around from an
earlier build. Reordered.

⚠️ **The gate is proven, not assumed.** The run against that red CI shows
`skipped` in the Actions history rather than deploying. `workflow_run` is used
rather than a `needs:` dependency precisely because a `needs:` job can be re-run
alone from the UI and would ship a red suite.

### Live

`https://dine.nokvo.org`, Let's Encrypt via HTTP-01, valid to 1 December 2026.
Deployed by the pipeline, verified byte-for-byte against the local tree.
Verified end to end: `/health`, `/ready`, `/dine`, `/login` and the marketplace
API all 200; `/metrics` **404 through the proxy** while Prometheus scrapes it
internally; HTTP 308s to HTTPS; Meta's verification handshake echoes its
challenge and an unsigned POST is **403**; and — the §70 fix, confirmed in
production — Redis holds `rl:searches:<the real client IP>` rather than one
bucket for the whole platform.

---

## 71. Plans, KYC, the agreement, UltraAdmin, and MFA (2026-09-02)

A restaurant could be trading on NOKVO Dine without NOKVO holding a single
document about who it was, a plan it had selected, or an agreement it had
accepted. This closes that, adds the tier that oversees it, and enforces a
second factor on staff sign-in.

### 71.1 The ₹7.5 service charge sits outside the restaurant's taxable value

The pricing sheet promised it and nothing charged it. It is a flat 750 paise per
ORDER — not per item, and not a percentage, because a percentage would make it a
commission, which is a different commercial relationship and a different
conversation with a restaurant. Not charged on an empty cart, the rule delivery
already follows, and shown to the diner in the Flow, the button cart and the
WhatsApp summary before they confirm.

⚠️ **It is NOKVO AI LLP's revenue on a document issued in the restaurant's
name.** §65 issues that tax invoice under the *restaurant's* GSTIN, so anything
inside `taxable_paise` is turnover **they** declare. The ₹7.50 has its own
column, prints as its own labelled line, and is never added to the taxable
value. Folding it in would overstate a restaurant's turnover and put a third
party's income inside somebody else's GST return.

### 71.2 KYC documents are private where menu photos are public

`app/core/storage.py` is public-read on purpose, and its docstring is right
about why: WhatsApp's Cloud API fetches media **by URL, unauthenticated**, so a
private object is one Meta cannot render. That reasoning covers photographs of
food. It does not cover a business PAN card.

`upload_document` is therefore not `upload_image` and must never become it:

| | `upload_image` | `upload_document` |
|---|---|---|
| transcodes | to JPEG | never — bytes stored as they arrive |
| ACL | `public-read`, explicitly | **none passed at all** |
| read by | a durable CDN URL | a 5-minute pre-signed origin URL |
| unconfigured | falls back to Azure | **refuses outright** |

⚠️ **Passing no ACL is what keeps an object private**, because Spaces defaults
to private and the image path has to *ask* for public-read. A test asserts no
ACL argument is passed at all, because an absence is exactly what an edit
"making it consistent with the image path" would remove.

⚠️ **And the fallback had to be removed, not inherited.** `upload_image` falls
back to Azure when `SPACES_*` is empty, and that container is public-read for
the same WhatsApp reason. A document path that kept that behaviour would publish
a PAN card the first time a setting was missing — a misconfiguration becoming a
disclosure.

**A restaurant delete now takes the files with it.** The cascade removes
`restaurant_documents` rows, but the objects live in Spaces — so without this a
deleted restaurant left business PANs in the bucket that nothing referenced any
more: personal data with no record of whose it was and no route to deleting it.
The route collects the keys before the cascade, removes them **after** the
commit (deleting first would destroy a live restaurant's documents on a
rollback), and names them in the audit row, which survives by design. The
existing schema-parity test caught the missing counts.

### 71.3 The circular requirement, and the signed handle that breaks it

Documents are compulsory *before* a restaurant exists, but
`restaurant_documents.restaurant_id` is NOT NULL. Three designs were possible:

- **multipart onboarding** — atomic, and it would have rewritten all 57 existing
  calls to `/restaurants/onboard` across four test files, none of which are
  about documents;
- **a drafts table** with a nullable FK and a sweeper — the wrong shape on the
  one table whose job is "this document belongs to that business";
- **a signed handle**, which shipped. Bytes go to Spaces immediately under their
  final private prefix; a short-lived JWT names the object; `onboard` redeems it
  inside the transaction that creates the restaurant.

The handle is signed rather than merely opaque: both endpoints are
superadmin-only so the threat is small, but an unsigned blob name is a free-text
field on the create call, and one copied line would attach one restaurant's
incorporation certificate to another. It carries its own `aud`, so a session
cookie cannot be presented as a document handle or the reverse.

⚠️ **A failed create deletes what it uploaded.** The rollback undoes rows, not
objects. `_discard_staged` is best-effort and loud — anything that survives is
logged by name, because the only thing worse than an orphaned identity document
is one nobody knows about.

⚠️ **The refusals run before Meta is called, and that ordering costs money if it
is wrong.** Meta's authorization code is single-use: spending it and then
discovering a missing PAN card sends the owner back through the whole Embedded
Signup popup. A test asserts Meta was never reached on a refused payload.

### 71.4 The owner accepts the agreement, on the owner's device

Onboarding happens on a rep's laptop with the owner beside them, and the easy
build is a checkbox the rep ticks. That produces a record saying **NOKVO's own
employee asserted the counterparty agreed** — worth nothing in the one situation
the record exists for, because it is NOKVO attesting to itself.

So the rep's screen carries a link, the owner opens it on their own phone at
`/a/<token>`, and what is stored is what a dispute actually asks about: version,
time, address, browser, typed name. `accepted_ip` comes from `client_key`, not
`request.client.host` — the latter would have recorded Caddy's address for every
acceptance, the one value that proves nothing.

⚠️ **And a proxy address is stored as NULL rather than as an answer.** This
column exists to distinguish the owner's phone from the rep's laptop; Caddy's
container address distinguishes nothing while *looking* like a real answer in a
dispute. False evidence is worse than none, so `_client_address` returns None
when the value it would store is one of our own proxies, and logs why. **That
makes the record depend on `TRUST_PROXY_HEADERS`** (§70), which is on in
production and deliberately off locally — if acceptances start arriving with no
address, that setting is the thing to check.

`app/legal/terms/v1.md` is written for **NOKVO AI LLP** and says plainly what was
asked: NOKVO is an aggregator and technology provider and not a party to the
sale; food quality, safety, hygiene, labelling and FSSAI compliance are the
restaurant's alone; delivery is not NOKVO's performance obligation whether by
the restaurant's own rider or a courier booked through the platform; and **Meta's
decisions are Meta's** — a banned number, a rejected template, a restricted WABA
or a changed policy is not NOKVO's liability and does not suspend the obligation
to pay. Liability capped at one month's fees, with indemnity for claims arising
from the food.

⚠️ **The terms are read from the repository, not from a table.** They are
reviewed, diffed and versioned with everything else; a copy in the database
would be a second definition that could drift from the one somebody reviewed.
`GET /api/terms` is public and un-gated, because a contract a restaurant is
asked to sign should be readable by their lawyer without a token.

⚠️ **Every restaurant is created shut.** `accepts_orders` starts false and flips
in the same transaction as the acceptance, so there is no state where a kitchen
is serving under an agreement nobody accepted.

### 71.5 The Razorpay plan id is a per-database column, not a constant

A plan id like `plan_Lskd8392jf` is issued **per Razorpay account**, so Test and
Live mode produce different ids for the same plan. Hardcoding one means whichever
environment it did not come from charges against a plan that does not exist
there — and the first evidence is a **failed charge on a real restaurant**, not a
failing test.

So the two halves live where they belong: the definition (code, months, ₹7,500,
what it unlocks) stays a closed constant in `app/models/plan.py`; the
`razorpay_plan_id` is a column on the `plans` row. §69 already gives `nokvo_dev`
and `nokvo_prod` separate databases, so the test id and the live id never meet
and no mapping is maintained by hand. `python -m app.billing.sync_plans` is the
idempotent seeder, matching on `notes.nokvo_plan_code` rather than on a display
name that anybody with dashboard access can edit.

⚠️ **`period=monthly` for every term, including the 12-month one.** The sheet is
explicit — *"payment is made monthly on the 1st. No full upfront payment
required"* — so a 12-month plan is twelve monthly charges. Creating it as
`yearly` would bill ₹90,000 in one go to somebody who agreed to ₹7,500 a month.

⚠️ **The boot check logs and does not block, which is the opposite of §69's
deployment check.** That one refuses to start because pointing a dev process at
the production database is a danger the process itself creates. This one depends
on somebody else's API being reachable, so blocking would let a Razorpay outage
take down ordering, WhatsApp, delivery and the console. A wrong plan id breaks
one recoverable monthly charge; an unbootable application breaks every kitchen.
The blocking gate is `sync_plans --check`, in a deploy step, where failing is
the point.

### 71.6 A failed charge does not switch a kitchen off

`pending_mandate` is a **normal state and a restaurant trades in it**. UPI
Autopay is approved in the owner's own UPI app, minutes or a day later, possibly
never — blocking go-live on it would strand a restaurant whose owner is standing
right there with a working kitchen.

`past_due` is a marker and a warning, not a shutdown. A charge fails for reasons
unrelated to willingness to pay — a bank outage, a daily limit, a mandate that
lapsed when a card was reissued — and a kitchen discovering mid-dinner that its
bot has stopped answering is far worse than a week of unpaid service. **It is the
diners who notice first, and they did nothing wrong.**

⚠️ **A late `charged` does not revive a cancelled plan.** Razorpay delivers
events out of order, and a stale success arriving after a cancellation must not
put a restaurant back on a plan somebody ended. An event naming a subscription
this deployment does not hold returns **200 and does nothing** — an error would
make Razorpay retry forever over the other environment's data.

### 71.7 §64's no-paid-placement non-goal changed, and what constrains it now

§64 removed an alphabetical tiebreak because an unearned advantage compounds,
and wrote **no paid placement** down as an explicit non-goal. The 9- and
12-month plans sell "Priority Recommendation", so the non-goal changed. The
reasoning did not, so the new key is bounded:

- ⚠️ **it sits below `_band`, never above it.** Money moves a kitchen *within*
  its distance band and never across one, so a paying restaurant 2.8 km away
  still cannot outrank a free one 400 m away, and "nothing further is ever
  recommended" still holds. Putting it above `_band` would sell the one property
  the marketplace is built on — silently, because the page would still look
  reasonable;
- it promotes and never suppresses: nothing is removed, no cap applied;
- `Subscription.has_priority` requires an **active** mandate, so "choose the
  plan, never approve the mandate" is not free ranking;
- ⚠️ **the page says so.** "Why these?" names the promotion, but only on rails
  that actually contain one — a disclosure that appears everywhere is read
  nowhere, and would be a lie on the rails that have none.

Two sentences became false the moment this shipped and are gone: the budget
rail's *"Nobody pays to be here"* and the far rail's *"Not a ranking."* Saying
either over a list that money reordered is exactly the claim §64's disclosure
exists to prevent. A test asserts neither phrase can return.

### 71.8 UltraAdmin: a tier with three things behind it

`app/models/user.py` warned that a tier "with nothing behind it is a lie the
type system tells". `ultraadmin` grants what `superadmin` cannot: **creating and
disabling staff accounts**, **every restaurant at full depth**, and **the audit
log of what other staff did**. Every test signs in as both roles, because one
that only ever signed in as an ultraadmin would pass identically if the guard
were an alias.

⚠️ **The panel cannot create its own tier.** A tier that replicates itself
through an HTTP call is one compromised session away from being permanent.
Minting an ultraadmin stays with `python -m app.promote --ultraadmin`, which
needs database access and therefore somebody who already holds everything.

⚠️ **And it cannot disable itself** — not paternalism, a lockout: it would lose
the tier that undoes it. Disabling **demotes rather than deletes**, so
`admin_audit_log.actor_user_id` keeps pointing at a row that exists; an
owner-role account with no restaurant cannot sign in at all, so demotion *is*
revocation.

Two bugs found wiring the role in, both of which would have bitten on first use:

- `User.is_superadmin` tested the role exactly, so an ultraadmin — a strictly
  *higher* tier — failed `login`, failed `require_superadmin`, and was bounced
  by the console's own gate. **The most privileged account on the platform could
  not sign in.** It now means "is staff"; `is_ultraadmin` is the narrow one. The
  same comparison had been copied into four frontend files, now one `isStaff()`.
- `DELETE /api/admin/restaurants/{id}` reaped users by `role != superadmin`,
  correct while superadmin was the only staff tier and a way to delete an
  ultraadmin the moment a second existed. It now selects `role == owner`, which
  is what the comment above it already said.

### 71.9 ⚠️ Hard MFA enforcement was a trap, and was replaced

The first design was "enrol out of band with `python -m app.mfa`, then deploy",
gated on `app.mfa status` reading `enrolled` everywhere. **That makes correct
operation depend on process being perfect exactly once.** One colleague who had
not enrolled, or whose phone broke the day before the deploy, is locked out
permanently, and the only repair is hand-editing `users` in production.

`users.mfa_grace_ends_at` replaces it:

| state | result |
|---|---|
| enrolled | a code, always — the window is ignored |
| unenrolled, window open | password alone, with a loud banner |
| unenrolled, no window | refused, told to ask an ultraadmin |

⚠️ **Enrolment beats grace, and that order is the point.** Checking the window
first would let an enrolled person skip their code whenever one happened to be
open — so a lost phone would be answered by waiting rather than by a recovery
code, and the second factor would be optional in practice while looking
mandatory in the code. Confirming an enrolment also **closes** any open window,
so the weaker credential never outlives its reason to exist.

⚠️ **The window forced a web enrolment flow into existence.** A banner telling
somebody to enrol is worthless if enrolment is a terminal command on a machine
holding database credentials. `/api/auth/mfa/{enrol,confirm}` and `MfaCard` let a
signed-in person finish it in the browser they are already in — **for themselves
only**; a route that enrolled somebody else is a route that takes their account.

**428, not 401, for "code needed."** 401 says the password was wrong and should
be cleared; 428 says it was right and one more thing is needed. Collapsing them
tells somebody their correct password was incorrect.

**Rate-limited per account, not per address.** Six digits is a million guesses
and an IP is free to rotate, so `client_key` — which every other limit uses — is
the wrong key. `ratelimit.allow` exposes the shared check for callers with their
own key.

`NULL` means **no grace**, which is the strict reading — so the migration alone
cannot let anybody in, and a helpful default would have quietly opened a
password-only window on every staff account.

### 71.10 The naive-datetime trap, for the third time

`DateTime(timezone=True)` describes the **column**; what a driver hands back is
the driver's decision, and SQLite has no timezone type at all. Comparing a naive
value against an aware `now` raises `TypeError` — invisible against Postgres, a
500 on whatever path did the comparison.

It landed three times: `app/discovery/market.py` (fixed by moving the comparison
into SQL), `mfa.in_grace` (the sign-in path), and `TermsAcceptance.live` (the
acceptance path). Three fixes in three places is how a fourth gets written, so
it is now one function: **`app/core/db.py:as_utc`**.

A related one: `accepted_at` serialised two different ways — aware with a `Z`
when freshly written, naive without one when read back. A client would have
parsed the second as local time, a silent hours-wide error on the single
timestamp that record exists to prove.

### 71.11 Recovery codes were unusable, and only a test knew

They were hashed in their printed form (`ABCDE-FGHJK`) and verified after
normalisation, so **every recovery code would have failed** — discoverable only
on the day somebody was locked out and reaching for one. Both sides now go
through one `_normalise`. The hyphen is a reading aid, not part of the secret.

### 71.12 What is deliberately not automated

- **Verifying a document.** Uploaded is not verified; a human ticks it and the
  row records which human. Rejecting one demands a reason, because whoever
  re-uploads needs to know what was wrong.
- **Minting an ultraadmin.** CLI only, for §71.8's reason.
- **Downgrading a `past_due` restaurant.** A deliberate, later act by a person.

### 71.13 Operational

```
python -m app.mfa status                    who is enrolled, who is on a window
python -m app.mfa grace <name> [days]       open a window for somebody locked out
python -m app.promote <name> --ultraadmin   the only way to mint the top tier
python -m app.billing.sync_plans            create/attach this account's plans
python -m app.billing.sync_plans --check    exits non-zero; belongs in deploy
scripts/with-db.sh nokvo_prod <command>     run against a database, URI never in argv
scripts/set-spaces.sh <env-file>            SPACES_* from a prompt, never in argv
python -m app.storage_check                 prove storage is right, on this host
```

⚠️ **`storage_check` runs where the credentials are, because the answer differs
per host.** Each of the four settings can be wrong in a way that looks fine: a
stale access key id reads as a deleted key, a capitalised region reads as a bad
secret, and a bucket in the wrong region answers `NoSuchBucket` exactly as a
missing one does. It checks **both directions on the one bucket** — a KYC
document must be refused anonymously, a menu photo must not — because verifying
only the first makes a disclosure invisible, and only the second makes every
dish photo silently vanish from diners’ conversations.

`scripts/with-db.sh` fetches the connection URI from `doctl` at run time — never
an argument, never in `~/.zsh_history`, never a file on the laptop — and reads
its production confirmation from `/dev/tty` so it cannot eat the stdin that
`app.promote --create` needs for the password.

**Still required before billing or KYC work in production:** `SPACES_KEY`,
`SPACES_SECRET`, `SPACES_BUCKET`, `SPACES_REGION`, `RAZORPAY_KEY_ID`,
`RAZORPAY_KEY_SECRET`, `RAZORPAY_WEBHOOK_SECRET`, and one run of
`sync_plans`. Both surfaces fail closed until then.

⚠️ **An anonymous probe cannot confirm a Spaces bucket exists.** DigitalOcean
answers `404 NoSuchBucket` to an unauthenticated caller either way — verified
against a name that cannot exist, which produced a byte-identical response.
Existence is only establishable with credentials, via `storage.head_bucket`.

**Confirmed live, 2026-09-02**, against `nokvo-dine-media` in `sfo3`:

| check | result |
|---|---|
| authenticated `ListBuckets` | the bucket exists |
| KYC document stored | 42 bytes, `application/pdf`, byte-identical — no transcoding |
| ⚠️ **unsigned read of the object URL** | **HTTP 403 — refused** |
| pre-signed read | HTTP 200, bytes match |
| after `delete_blob` | HTTP 404 |
| menu photo, same bucket | HTTP 200 — still public, which WhatsApp requires |

The last two rows are the pair that matters: **both paths now write to the same
bucket**, so "documents are private" had to be true without making menu photos
private, which would leave Meta unable to render them.

⚠️ **Two credential traps, both found the hard way and both now handled.**

- **The region is capitalised in the console and lowercase in the signature.**
  DigitalOcean displays `SFO3`; the endpoint hostname is lowercase and the
  region is an input to SigV4, so a capitalised value fails with
  `SignatureDoesNotMatch` — an error that says nothing about capitalisation and
  sends whoever hit it looking at their secret key. `spaces_region` is
  normalised by a validator so no call site has to know.
- **A regenerated Spaces key changes the ACCESS KEY ID, not just the secret.**
  Pairing a new secret with the old id fails as `InvalidAccessKeyId`, which
  reads like a deleted key rather than a mismatched pair. `doctl spaces keys
  list` shows the id that currently exists; the secret is shown once, at
  creation, and `doctl spaces keys get` returns an empty Secret Key column
  forever after.

---

## 72. The owner takes the conversation back (2026-09-03)

Coexistence (§13) already assumes the owner types on the same number the bot
answers on — `WhatsAppAccount.on_business_app`'s own docstring puts it
plainly: "the owner keeps replying by hand in the app, and NOKVO messages at
scale on the same number." Nothing acted on that. When an owner answered a
diner personally, the bot kept answering too, and the diner got two voices in
one thread.

Two controls now exist. Automatic: when the owner replies to a diner from
their own WhatsApp, the bot goes silent in **that one conversation** for ten
minutes, then resumes — sliding, so a conversation the owner is actively
running never reopens under them mid-sentence. Manual: a switch on the
console's WhatsApp page turns the bot off for the **whole restaurant** until
it is turned back on.

Both are new. There was no pause, handoff, takeover, snooze or human-agent
concept anywhere in this codebase before this. `Restaurant.accepts_orders`
(§28) is a different switch — it stops order *admission* while the bot keeps
talking and explains the refusal. This stops the talking.

### 72.1 Detection is Meta's echoes, and it is Coexistence-only

The only signal that the owner typed something is Meta's echo webhook —
`smb_message_echoes` for Coexistence, `message_echoes` otherwise. Which fields
get delivered is a Meta App Dashboard setting, not a code path:
`MetaOnboarding.ensure_subscription` (§36) subscribes the *app* to a WABA's
webhooks with no `subscribed_fields` parameter at all.

A new walker, `routing.iter_echoes`, keys off `change["field"]` the way
`handle_account_updates` already does — unlike `routing.iter_messages`, which
reads only `value["messages"]` and, by construction, already ignored every
echo envelope before this landed. That has to stay true: an echo reaching the
diner pipeline would mean the bot trying to answer its own owner.

⚠️ **On a Cloud-API-only number there is no handset inbox for an owner to type
in, so there is no echo to detect.** The automatic pause literally cannot fire
there. That is a property of Meta's platform, not a gap in this feature — the
console switch is the only control on such a number.

### 72.2 ⚠️ The self-echo trap

Meta may echo a message the business sent through the API, not only one typed
by hand. Unfiltered, the bot would pause itself after every single reply it
sends — reply, ten minutes of silence, reply, ten minutes of silence — which
presents as the bot being broken, not as it stepping back.

The guard is a ledger, `bot_sent_messages`: every id the platform sends is
recorded, by `gate.RecordingChannel` (wrapped once, where
`registry.provider_for` resolves the tenant's channel in `handle_inbound`) and
by `Notifier.drain_once` (in the same transaction it already commits). An echo
whose id is in that ledger is our own send, echoed back — not the owner —
and is skipped rather than paused on.

Pruned on the *write* path (`gate._record_sent`), not on the read path where
echoes arrive: a restaurant whose Coexistence fields are not yet ticked on in
the Dashboard sends messages constantly while producing zero echoes, and
pruning only when an echo shows up would leave the table growing forever for
exactly that restaurant — the fate `processed_messages` already has (nothing
prunes it) and the one this table does not repeat. An hour's retention is
generous; the guard only needs to outlive the seconds between a send and its
echo.

### 72.3 Where the state lives, and why neither check is cached

`DinerSession.bot_paused_until` — nullable, on the table already keyed
`(restaurant_id, diner_wa_id)`, which *is* the conversation. Self-expiring:
nothing sweeps it, an expired timestamp simply reads as "not paused," the same
shape `pending_quote`'s deadline already uses.

`WhatsAppAccount.bot_enabled` — `NOT NULL DEFAULT TRUE`, beside `cart_flow_id`
/ `customize_flow_id` / `tracking_flow_id`, the existing per-account behaviour
config. Not on `Restaurant`: the bot also answers the web chat widget
(`app/chat/api.py`), which this switch does not touch, and `Restaurant`
already has `accepts_orders`, which means something adjacent.

⚠️ **Neither check is cached**, unlike tenant resolution and channel lookup,
which are both 60-second process-local caches. Those are fine for "which
restaurant owns this number" — that changes on a timescale of onboarding. A
switch whose entire purpose is "stop talking now" cannot carry a stale minute,
especially split across the two uvicorn workers this deploys with, where a
process-local cache would not even agree with itself.

### 72.4 The gate sits above every branch, and still claims the message

`app/messaging/gate.py` is checked in `handle_inbound`, between the restaurant
loading and `registry.provider_for` — above all ten branches (catalog order,
Flow submission, every tap, FORGET ME, the cart shortcut, the LLM pipeline).
One `continue` there suppresses all of them, and it is above `IntentRouter
.route` and `ReplyComposer.compose`, so a paused conversation spends **zero
LLM tokens**.

⚠️ **The message is still claimed.** `Notifier._within_window` reads
`processed_messages.received_at` as WhatsApp's 24-hour customer-service
window; skipping the claim would make a paused diner look unreachable to it
and leave the provider redelivering forever. Same shape `_record_unroutable`
already uses: claim, mark `ignored`, commit.

No `mark_read` while paused or switched off. Silence means silence — on a
Coexistence number the owner's own app ticks the message when they read it,
and a second tick from the platform would be narrating over them.

### 72.5 What still goes out while paused, and what doesn't

| | conversation paused (10 min) | console switch off |
|---|---|---|
| Bot replies to that diner | held — nothing sent | held, for every diner |
| Order notifications for that diner | **held**, not dropped — retried on a later `Notifier` tick once the pause lifts | **sent** — an order already placed is still owed its status |
| Read receipts from the platform | none | none |

The two rows differ on purpose. A ten-minute pause is short enough that
holding an "out for delivery" update rather than sending it mid-owner-reply
costs nothing — it goes out within minutes regardless. A console switch can
stay off for days; holding order updates that long would strand a diner
mid-delivery on a control that was never meant to touch orders already placed.

`Notifier.drain_once` therefore checks the pause and holds the row (stays
`pending`, not `skipped_window`/`skipped_opted_out` — those are terminal); it
deliberately does **not** check `bot_enabled`.

### 72.6 The console switch

`PATCH /api/whatsapp/bot`, on the existing owner router, tenant-scoped through
`RestaurantId` (§15) like every other owner endpoint — never a `restaurant_id`
in the path, which `tests/api/test_route_authz.py` enforces for the whole app.

Added to the WhatsApp console page, whose own docstring made the CONNECTION
deliberately **read only**: "a second set of controls here would be a second
door into the same state machine, and one of them could retire a live
connection in the middle of a dinner service." This switch is not that door:
it changes no `ConnectionStatus`, calls no Graph API, and cannot connect,
migrate or retire a number. It flips one boolean the owner is entitled to flip
without a NOKVO rep in the loop, exactly as freely as they already read
`GET /connection`.

### 72.7 Migration and tests

One hand-written revision (`1de941d15892`, head `b83e15c7a204`):
`whatsapp_accounts.bot_enabled` (`server_default=true`), `diner_sessions
.bot_paused_until` (nullable), and the new `bot_sent_messages` table. Every
existing account keeps a working bot; every existing conversation reads as not
paused.

`backend/tests/channels/test_bot_pause.py` — nine tests, covering: an owner
reply silences only that conversation; another diner's conversation is
unaffected; the pause expires; an echo of the platform's own send does not
pause anything (§72.2's trap); a paused message is still claimed (the 24h
window regression); a catalog order — the branch claimed first, ahead of the
router — is frozen too; a held notification stays `pending` rather than being
dropped; the console switch silences every conversation; and order
notifications still go out while that switch is off.

### Verification

```
cd backend && python -m pytest -q -m "not live"
```

**2676 passed, 21 skipped, 0 failed** — the full suite, including the nine new
tests and the existing suite unaffected.

```
cd frontend && npx tsc --noEmit && npm run lint && npm run build
```

Type-checks clean; lint clean on every file this change touches (the
pre-existing failures in `MfaCard.tsx`, `DeliveryPartners.tsx`,
`WalletCard.tsx`, `TrendLines.tsx` and `StaffTable.tsx` predate this work and
are untouched by it); `npm run build` completes and lists `/whatsapp` among the
static routes.

⚠️ **Not yet verified: live, against a Coexistence WABA.** This needs, in
order: ticking `smb_message_echoes` and `message_echoes` on in the Meta App
Dashboard; confirming an owner's reply from the WhatsApp Business app actually
arrives as an echo and quiets the conversation; confirming — the open question
§72.2 could not settle without a live account — whether the bot's *own* API
sends also come back as echoes, and that the ledger correctly absorbs them
either way; confirming an unrelated diner keeps getting answered during the
pause; and flipping the console switch against a live number. None of this is
reachable from the test suite alone, and it is the condition on which §72.1's
Dashboard-only claim and §72.2's guard both rest.

## 73. Pidge becomes a restaurant's own account, and the console gets a delivery switch (2026-09-03)

§50 attached Uber Direct with a mistake that would never have shown up; §54
added Pidge as an aggregator inside the aggregator; §56 gave a restaurant the
self-delivery switch, flippable only by a superadmin; §58 put courier delivery
on a NOKVO-custodied prepaid wallet. All four assumed the same operator: a
NOKVO rep with database access, running `python -m app.couriers` or `PATCH
/api/admin/restaurants/{id}`. Nobody at a restaurant could choose their own
delivery, or connect their own courier, without asking NOKVO to do it for them.

This section moves that choice to the restaurant, makes Pidge the one courier
behind it, and answers the question the choice raises immediately: Pidge
deducts from a wallet at the moment an order is placed, and that wallet has to
be kept full somehow.

### 73.1 The money does not pass through NOKVO

**Historical decision:** §132 reverses this for diner food payments through
Cashfree Easy Split. The restaurant-owned Pidge wallet described below still
works this way; diner collections and courier-wallet funding are separate.

Pidge's own terms are explicit: *"The Delivery Service charge shall accrue to
Pidge from the time of placement of order, and deducted immediately from the
Digital Wallet."* An account with an empty wallet does not book. Pidge
publishes no recharge API — topping up is a dashboard action, amount, payment
type, Recharge — so nothing here can automate it.

Two ways existed to fund that wallet. One NOKVO-owned Pidge account, topped up
by restaurants through the existing Razorpay flow and kept full as an ops
task — which means the restaurant's money reaches NOKVO's own account first.
Or each restaurant opens its **own** Pidge business account, and funds it
directly. The second is what shipped: NOKVO stores the credentials to book
with, and never touches the money.

### ⚠️ 73.2 Two wallets now share a name, and they are not the same wallet

`delivery_wallets` (§58) is NOKVO-custodied and Razorpay-funded; it exists to
hold a delivery when NOKVO's own float can't cover a courier's price, and no
restaurant has ever actually been put on it. The wallet this section is about
lives on the restaurant's **own** Pidge account. NOKVO can never credit it,
debit it, or — in the common case — even read its balance. The two are
unrelated ledgers that happen to be called "the delivery wallet" in
conversation, and every place in the code that could confuse them says so:
`CourierAccount`'s new columns, `app/api/courier.py`'s docstring, and the
console page itself, which renders both — the §58 wallet as a hold that blocks
switching *to* self-delivery, the Pidge wallet as a balance that blocks
*dispatch*.

### 73.3 Uber Direct, off by configuration

`settings.delivery_providers_enabled` (`app/core/config.py`) defaults to
`["pidge", "shadowfax", "fake"]`. `app/delivery/registry.py:build_courier`
checks it before any provider branch runs — a provider missing from the list
never becomes a courier, no matter what `courier_accounts.enabled` says or how
good its credentials are. This is deliberately not a deletion: `uber.py`, its
tests, and §50/§52's live-integration lessons all survive untouched. Putting
Uber Direct back is one line in one setting. The webhook branch in
`app/api/delivery.py` stays too, so a delivery already booked before the
switch flipped can still finish.

### 73.4 Credentials arrive over HTTP for the first time

Every courier before this was attached through `python -m app.couriers`,
whose docstring is emphatic that a secret must never be a command-line
argument — "that is exactly how a credential outlives the person who typed
it." The console's equivalent discipline, in the new `app/api/courier.py`
(`/api/delivery/*`, tenant-scoped through `RestaurantId` like every other
owner route):

- The password is **write-only**. `PUT /partner` accepts it; nothing this
  module returns ever contains it, and `PartnerOut` is built field by field
  rather than from the ORM row — the same discipline `ConnectionOut`'s
  docstring states for WhatsApp.
- **The probe runs before the row is written.** A typo is a 400 with nothing
  stored, never a connected-looking row that quietly never books.

### ⚠️ 73.5 `quote()` is the wrong check for a bad password

The CLI's own `probe` command, and the first version of the console's connect
flow, both proved credentials by calling `courier.quote(...)` and seeing
whether it raised. It doesn't, for a bad password: `Pidge._token()` classifies
a failed login as `permanent=True` (`400 <= status < 500 and status != 429`
does not exclude 401), and `quote()` treats any permanent `CourierError` as an
ordinary decline — "no network covers this journey" — and returns `None`.
A wrong password and an unquotable route are indistinguishable at that layer.

`Pidge.verify_credentials()` exists because of this: it calls `_token()`
directly and lets a failed login raise, rather than swallowing it. The console
calls this, not `quote()`, and so does the "I've topped up" probe. The CLI's
own `probe` command still has the old blind spot and is unfixed by this
change — worth knowing before trusting a "declined" result from it as proof of
nothing.

### 73.6 Discovering the wallet is dry

No documented Pidge endpoint reports a balance, so `courier_accounts.
balance_paise` stays `NULL` — meaning "we cannot see it," never zero, the same
distinction §58 draws about a missing wallet row — and the console says the
balance lives on Pidge's own dashboard. What *is* reliable is Pidge's own
refusal: `_request` in `app/delivery/pidge.py` classifies a `POST /order` 4xx
against `_FUNDS_MARKERS` — a **provisional** word list (`"wallet"`,
`"insufficient"`, `"balance"`, `"recharge"`, `"low fund"`), pending a real
refusal captured from the live API and pinned as a fixture the way every other
Pidge response already was (§54's discipline). A match raises
`CourierFundsExhausted(CourierError)`.

`app/delivery/dispatcher.py`'s `_place` catches it separately from an
ordinary `CourierError`, before the generic handler: it stamps `account.
funds_exhausted_at`, and **gives the attempt back** — `_book` had already
incremented `delivery.attempts` before it knew the wallet was dry, and
undoing that is what keeps a top-up from racing a five-attempt give-up clock
it never should have been running against. Nothing about the courier is
unreliable, so `registry.record_failure` is never called either — the same
reasoning §54 gives for not opening a circuit over a permanent decline.

A second guard sits in `_book`, above the attempt counter, beside the
existing §58 wallet check: `registry.all_funds_exhausted` skips a restaurant
whose every enabled account is on hold, so a wallet already proven empty is
not re-asked every ten seconds. `CourierAccount.funds_on_hold` bounds this by
`FUNDS_COOLING` (ten minutes, not the circuit breaker's `COOLING` — a dry
wallet is not a courier being down) — so the hold **releases on its own** once
that elapses, exactly the way §58 designed the wallet check to. The console's
"I've topped up" button (`POST /partner/probe`) exists only to skip the wait:
it re-authenticates and clears the hold immediately on a pass, though — per
73.5 — a passing login proves the credentials still work, not that the wallet
is funded. Only a real booking attempt can prove that, which is why the hold
still has to release into an actual retry rather than staying cleared forever
on a probe alone.

### 73.7 The console page

`frontend/app/(console)/delivery/page.tsx`, added to `NavBar` between Menu and
Customer Support. Three sections: who delivers (the same accessible switch
pattern as the WhatsApp bot toggle and the staff console's self-delivery
card), the Pidge connection (connect form, verified/last-error line, enable
toggle, disconnect), and the Pidge wallet (balance when known, the
funds-exhausted warning, a link out to Pidge, "I've topped up").

Switching **to** Pidge is ungated. Switching **to** self-delivery keeps §58's
rule — refused while `delivery_wallets.balance_paise > 0` — but the console no
longer lets an owner discover that as a failed click: `GET /api/delivery`
returns a `wallet_hold` object naming the balance and the reason, and the
switch renders disabled with it, before any PATCH is attempted. Switching
**away** from self-delivery is never blocked by that wallet, in either
direction — the rule is about money committed to couriers while a restaurant
was using them, not a reason to trap them on a rider they no longer want.

### 73.8 `diner_addresses.state`, the missing column that would have made this decorative

`app/delivery/pricing.py` has said since §54 that `DinerAddress` has no
`state` column, so a saved-address checkout always sends Pidge a dropoff with
`state=None`, reads as `unquotable`, and falls back to the flat fee. With Uber
Direct in rotation this was invisible — "the order takes another courier" is
what actually happened. With Uber Direct off by 73.3, it would have become
"the order takes no courier at all," and a restaurant that just connected
Pidge and flipped the switch would have seen nothing change.

Four edits and a column: `DinerAddress.state` (nullable, `String(80)`);
`Places._STATE_TYPES = ("administrative_area_level_1",)`, read the same way
`_CITY_TYPES` already is; `app/chat/address.py`'s `_CARRIED` tuple and
`apply_resolved`, carrying it the way `city` and `pincode` are; and — found
only by tracing where `dropoff_from_order` actually reads a `state` key from —
`DinerAddress.snapshot()`, which had never written one into `order.
delivery_address` at all. Without that last edit the column would have filled
in for new addresses and the order snapshot would still have shown up empty.

### Migration

One hand-written revision (`3d5e6c8d258d`, head `1de941d15892`):
`courier_accounts.{verified_at, last_error, funds_exhausted_at,
funds_warned_at, balance_paise, balance_checked_at}`, all nullable, and
`diner_addresses.state`, nullable. No enum migration — `CourierProvider` is
`Enum(native_enum=False)`, plain VARCHAR, the same reason §54 needed none.

Round-tripped against a disposable `pgvector/pgvector:pg16` container (the
Azure test database was unreachable from this machine, as §65 already
recorded): the full 45-revision chain applies cleanly to head, `downgrade -1`
removes exactly the seven new columns and nothing else, and `upgrade head`
restores them.

### Verification

```
cd backend && python -m pytest -q -m "not live"
```

**2721 passed, 21 skipped, 0 failed** (2742 collected, matching `--collect-only`
exactly; this run's own final summary line did not print — a pre-existing
quirk of this environment's pytest output capture, unrelated to the change —
so the count is the progress-line dots with `-p no:warnings`, not a grep for
"passed", which double-counts sentence periods in the warnings section). New:
`tests/delivery/test_registry.py` (the
provider kill-switch), `tests/delivery/test_pidge.py` (the funds-exhaustion
classification and `verify_credentials`, both pinned as provisional pending a
captured live refusal), `tests/delivery/test_dispatcher.py` (a funds-exhausted
account holds, burns no attempt, and books once `FUNDS_COOLING` elapses — no
button required), `tests/api/test_delivery_settings.py` (all six routes:
tenancy, the password never echoed, the §58 wallet-hold rule, and a rejected
probe that must not clear a real hold).

```
cd frontend && npx tsc --noEmit && npm run build
npx eslint "app/(console)/delivery/page.tsx" lib/api.ts components/NavBar.tsx
```

Type-checks clean; build completes and lists `/delivery` among the static
routes; lint clean on every file this change touches. The pre-existing
failures in `WalletCard.tsx` and its neighbours (§72's Verification already
named them) predate this work and are untouched by it.

⚠️ **Not done.** `_FUNDS_MARKERS` is a guess, not a measurement — no real
"wallet empty" refusal has been captured from Pidge's live API, unlike every
other response `test_pidge.py` asserts against. `pidge_topup_url` is likewise
unverified — a starting guess at the dashboard's login path, not a confirmed
one. Whether a Pidge balance endpoint exists at all (73.6's Tier 2) was never
checked against the live API. And nothing here has run against a real Pidge
vendor account with a funded wallet: connecting real credentials, draining a
real wallet and watching a delivery hold, topping up and watching it release,
and quoting a real saved address with `state` now filled in, are all
unverified — the same shape of gap §58 left open, for the same reason.

---

## 74. NOKVO staff sign in with Google, and MFA survives the switch (2026-09-03)

§8 built name-and-password sign-in for staff. §39/§40 added Facebook Login,
scoped to owners only because Meta's own App Dashboard refuses this app an
identity-only Facebook login in production (line 733). §71.9 put a TOTP second
factor in front of both, with a grace window so enforcement could not lock out
every colleague on one bad deploy. This section replaces the staff password
with Google OAuth, keeps that second factor exactly where it was, and closes a
hole the exploration for this change found sitting in production code since
the day Facebook Login shipped.

### ⚠️ 74.1 Facebook sign-in bypassed MFA, and had since it existed

`_require_second_factor` has exactly one call site in the whole backend —
inside password `login`. `POST /api/auth/facebook` was three lines: identify,
resolve the account, set the cookie. Any staff account with a linked Facebook
id could sign in with no second factor at all, and nothing about that route
looked wrong on its own — the gate simply was never wired to it.

What kept this from being a live incident was accidental: the same App
Dashboard limitation that scoped Facebook to owners (§39) also meant
`facebookLogin` was dead code in the frontend, never called. Latent, not
exploited — but reachable, and exactly the trap a second OAuth provider would
have inherited by being written as a copy of the first. `facebook_login` now
refuses any `is_superadmin` account outright, pointing at Google. Owners were
never staff to begin with, so nothing changes for the one audience that could
actually use the route.

### 74.2 A standalone OAuth client, unlike Facebook

`identity/facebook.py` reuses `whatsapp_app_id`/`whatsapp_app_secret` because
Meta ids are app-scoped, and a second Meta app would hand one human a
different id. Google carries no such coupling — `app/identity/google.py` gets
its own `google_client_id`/`google_client_secret`, needs no App Review, and
(unlike the Meta app, per §39) `http://localhost:3000` is a valid authorized
JavaScript origin, so this flow is testable locally.

The exchange is two legs where Facebook needed three — Google's `id_token`
carries the display name too, so the cross-check leg collapses away:

    POST https://oauth2.googleapis.com/token   code -> id_token
    verify id_token locally against Google's JWKS

⚠️ **`redirect_uri` must be the literal string `"postmessage"`.** This is
Google's fixed value for a code issued to a popup rather than a redirect, and
it is the exact analogue of Facebook's empty `redirect_uri` for the identical
reason: the code was never issued against a redirect at all. Getting it wrong
only fails against the real endpoint — nothing in a payload shape would catch it.

⚠️ **The JWKS is fetched with `httpx`, not `jwt.PyJWKClient`.** `PyJWKClient`
makes its own blocking `urllib` call, which would stall the event loop this
whole app runs on — and every outbound call this suite fakes is faked by
monkeypatching `httpx.AsyncClient`, so a JWKS fetched any other way is a JWKS
nothing here can mock.

### 74.3 Two requests, not one, because an authorization code cannot carry a TOTP

The password flow answers "code needed" with a 428 and has the browser
resubmit the whole form — name, password, and now a code. That cannot work
for Google: the authorization code is single-use and already spent by the
time somebody reaches for their phone, so there is nothing left to resubmit.

`POST /api/auth/google` proves identity, then consults the same `mfa.gate()`
password login already uses. `not_required` and `grace` set the cookie
immediately; `blocked` raises the same 403; `code_required` sets **no
cookie** and returns 428 with a short-lived pending token instead —
`POST /api/auth/google/mfa` redeems that token and a code for the session.

⚠️ **The pending token omits `sub` on purpose.** `create_mfa_pending_token`
(`app/core/security.py`) carries `uid`, never `sub`, and `read_session_token`
reads `payload["sub"]` inside a `try` that catches `KeyError` — so the pending
token, presented as the session cookie, is refused **by construction**, not
by a check somebody could forget to add or later delete. It also carries its
own `aud`, the same rule `app/kyc/staging.py` and `app/platform_bot/links.py`
already set, which is what stops the reverse: a real session token has no
`aud` at all, so it cannot be replayed as a pending token either. Both
directions are pinned as tests.

### ⚠️ 74.4 Match the subject; provision by email exactly once

`google_sub` is what every sign-in after the first checks. `google_email` is
a promise an ultraadmin makes in advance
(`python -m app.promote --google-email`), and the FIRST Google sign-in that
matches it — for an account with no subject bound yet — redeems that promise.
Every sign-in after that ignores the email entirely.

That order is what stops a reassigned Workspace address from being a
takeover. If the email lookup also matched a row whose subject is already
bound to somebody else, a recycled address would silently inherit the
previous holder's console access. Filtering to `google_sub IS NULL` makes an
already-bound row simply invisible to this path; rebinding one is
`python -m app.promote`, deliberately a database-access act, the identical
trust boundary that mints an ultraadmin.

Non-staff are refused with the same sentence whether no account matched at
all, or a matched one was not staff — `_account_for`'s own reasoning for
Facebook (§40), applied here so a stranger cannot use the difference to probe
for which NOKVO accounts exist.

### 74.5 The cutover is a flag, not a migration

§71.9's lesson: hard MFA enforcement made correct operation depend on process
being perfect exactly once, and one unenrolled colleague meant a lockout with
no repair short of editing `users` in production. Cutting staff to Google-only
has the identical shape — if nobody has a bound `google_sub` on deploy day,
every staff member is locked out, and the repair needs production database
access precisely the way MFA's did.

So `settings.staff_google_only` starts `False`. The migration adds two
nullable, unique columns and enforces nothing — the same discipline
`a71c4e8d5b93_mfa.py`'s docstring states for MFA, word for word applicable
here. `python -m app.promote --audit` lists every staff row and whether it
has bound a subject; the flag does not flip to `True` until that list shows
`bound` for every one of them. `login()` then refuses a staff password with a
sentence pointing at Google, checked in the same position — after the
password, like the staff-only check beside it — for the identical reason:
refusing earlier would answer "is this account staff, and has it moved?" to
anyone who typed a name.

Retiring `POST /api/auth/login`, `PUT /api/auth/password`, and
`users.password_hash` itself is a follow-up change, not this one — the same
way §69/§70 keep an operational step as an operator's own act rather than
something a deploy performs unattended.

### 74.6 What no longer gets a temporary password

`POST /api/ultra/staff` used to generate one, hash it, and hand it back once
— "shown once, stored only as a hash." New staff created from this route now
supply a `google_email` instead; `password_hash` stays null from the moment
the row exists, and there is nothing to relay, read out on a call, or leak in
a screen share. The MFA grace window still opens at creation, for the
identical reason it always did — a new account cannot enrol a second factor
without a session, and cannot get a session without one, and creation is the
one moment breaking that circle is obviously safe.

### Migration

One hand-written revision (`10eec4108bf9`, head `3d5e6c8d258d`):
`users.google_sub` and `users.google_email`, both nullable, both unique,
null in every existing row. Copied from `39abd1e38b90_facebook_login.py`'s
shape, minus its `password_hash` alter — that column stays exactly as
nullable as §39 already left it.

Round-tripped against a disposable `pgvector/pgvector:pg16` container, the
same way §73 verified its own migration — the Azure test database remains
unreachable from this machine (§65). The full 46-revision chain applies to
head, `downgrade -1` removes exactly the two new columns and their indexes,
and `upgrade head` restores them.

### Verification

```
cd backend && python -m pytest -q -m "not live"
```

**2747 passed, 21 skipped, 0 failed** (2768 collected; counted from the
progress-line dots with `-p no:warnings`, the method §73 corrected to after
its own dot-count was contaminated by sentence periods in a warnings
section). New: `tests/api/test_google_login.py` (24 tests — provisioning,
subject-vs-email matching, the reassigned-address refusal, `id_token`
verification failure modes, and the pending-token step in both directions);
`tests/api/conftest.py`'s new `google` fixture mints a **real RS256-signed
JWT** against a throwaway key and serves its public half from the mocked
JWKS branch, never a hand-written payload — §53's lesson, the same reason
every Pidge fixture is a captured response rather than an invention.
`tests/api/test_facebook_login.py` and `tests/api/test_ultra.py` updated for
the staff refusal and the no-password `create_staff` contract respectively.

```
cd frontend && npx tsc --noEmit && npm run build
npx eslint components/AuthForm.tsx components/GoogleButton.tsx components/AccountPanel.tsx components/ultra/StaffTable.tsx lib/api.ts lib/google.ts
```

Type-checks clean; build completes and lists `/delivery` and every other
existing route unchanged; lint clean on every file this change touches
**except** `components/ultra/StaffTable.tsx`, whose
`react-hooks/set-state-in-effect` failure on its pre-existing `load()` call
predates this change (confirmed by linting the file before these edits were
applied) and is untouched by it.

⚠️ **Not done.** No Google Cloud OAuth client exists yet, so nothing above has
run against the real token endpoint — the `postmessage` redirect quirk, the
live JWKS, and the popup itself are all exercised only against the `google`
fixture's mocks. The authorized JavaScript origin and the client credentials
have to be created in the Google Cloud console, and `google_client_id`/
`google_client_secret` set, before any of this reaches a real sign-in. And the
cutover itself — provisioning every current staff member with
`--google-email`, running `--audit`, and flipping `staff_google_only` — is the
operator sequence §74.5 describes, none of which this change can perform on
its own. §58's "Not done" is the precedent for saying so plainly rather than
reporting the feature cut over.

---

## 75. A Google-verified address, always — and the console gets its own (2026-09-03)

Two asks: stop diners typing free-text delivery addresses into the WhatsApp
Cart Flow, and give restaurants the same Google Places lookup for their own
dropoff location in the console.

### The diner half was already built and simply switched off

§45 built the whole pipeline — `app/chat/places.py`, `app/chat/address.py`'s
`AddressResolver` — and it was already wired into the Flow's address
submission (`navigation.py`'s `CartFlow.submitted`: *"THE SAME RESOLVER THE
CHAT PATH USES, so an address typed into the Flow gets Google's candidates and
the radius check exactly as one sent as a message does"*). It sat inert for a
week because `GOOGLE_PLACES_API_KEY` was never set anywhere, including
production's `/opt/nokvo/.env`. It is set now in `backend/.env` for local dev;
**production still needs a human to add the same line on the droplet and
restart the container** — no code path reaches that file.

### ⚠️ §45's central rule is reversed, deliberately, on request

§45 built this pipeline around one sentence, tested from every angle:
*"Google is a dependency of a nicety, never of ordering."* Every failure —
no key, a timeout, a lane it had never heard of, a Details call with no
coordinates — ended with the diner's typed text stored verbatim and the order
placed. "Use what I typed" was always the last row of the confirmation list,
on purpose.

That row is gone. A Google-verified pick is now **required** to place a
WhatsApp order — asked for explicitly, with the tradeoff stated plainly first:
a Google outage, a revoked key, or a misconfigured Cloud Console project can
now stop a diner from checking out, which is exactly the failure §45 was
built to make impossible. The choice was made anyway, in favour of never
storing an address with no coordinates behind it.

What stayed the same: `Places` still never raises — `configured` being false,
a timeout and "no candidates found" all still collapse to an empty list, the
same contract §45 tested. What changed is what the caller does with an empty
list. `AddressNavigation.from_text` and `._picked`
(`backend/app/chat/navigation.py`) no longer fall through to
`AddressBook.remember` with the raw text; they send
`render.address_not_verified()` and leave `ADDRESS_STAGE` set, so the diner's
next message is read as another address attempt — the same retry mechanic §43
built for a too-short answer, reused rather than duplicated. `addr:pick:raw`
is still a recognised tap id, only so a list message sent before this deploy
does not dead-end; nothing sends that row any more.

A new counter, `nokvo_address_verification_retries_total{reason}`
(`app/core/observability.py`), exists for the one way this can fail silently:
a key that stops working in production looks identical to "diners keep
mistyping" unless someone is watching for it.

`tests/cart/test_address_resolution.py` and `tests/cart/test_order_flow.py`
were rewritten rather than patched around — half of the former file existed
specifically to prove the old rule, so its docstring says so. New coverage:
a Flow submission where Google returns candidates (the untested branch
before this), and a full retry loop proving a failed lookup is not a dead
end.

### The console had no self-service location at all

Not a smaller version of the diner feature — a different gap. Only NOKVO
staff could set a restaurant's `latitude`/`longitude`, through
`(admin)/admin/restaurants/[id]`'s `RestaurantForm.tsx`, and even that form
was missing the input even though the backend already accepted the field.
The Pidge courier partner form had the identical gap independently. Neither
needed a migration — every column already existed.

**`GET /api/places/autocomplete` and `GET /api/places/details`**
(`backend/app/api/places.py`) are a thin proxy over the same `Places` client
the diner path uses — no new Google-calling code, just a stable response
shape. Gated behind `CurrentUser` only, not `RestaurantId`: a place
suggestion belongs to nobody, and the staff admin form needs to call this for
restaurants a staff account has no tenant link to. The frontend never talks
to Google directly, matching the precedent `trackingMapUrl()` already set for
the Maps key: *"a server-side credential... publishing it would expose it to
every viewer."*

**`PATCH /api/delivery/location`** (`backend/app/api/courier.py`) moves
`latitude`/`longitude`/`delivery_radius_km` out of staff-only
`PATCH /api/admin/restaurants/{id}`, the same move §73 made for
`self_delivery`. Bundled as one endpoint rather than split, because they
answer one question together — how far can this kitchen deliver — and a page
setting one without the other would leave the radius check reading a
mismatched pair.

Three frontend surfaces share one component, `PlacesAutocomplete.tsx`: the
staff admin form, a new restaurant self-service page at `(console)/settings`
(nothing lived at that route before), and the Pidge `ConnectForm` on
`(console)/delivery`, which also gets its coordinates prefilled with the
resolved city/state/pincode Pidge's own create-order already required.

| What | Where |
|---|---|
| The diner-side reversal | `app/chat/navigation.py`, `app/chat/render.py`, `app/chat/address.py` |
| The retry metric | `app/core/observability.py` — `ADDRESS_VERIFICATION_RETRIES` |
| The places proxy | `app/api/places.py`, `app/schemas/places.py` |
| The console's own location | `app/schemas/courier.py` — `LocationIn`, `app/api/courier.py` — `set_location` |
| The shared widget | `frontend/components/PlacesAutocomplete.tsx` |
| Restaurant self-service | `frontend/app/(console)/settings/page.tsx` |
| Tests | `tests/cart/test_address_resolution.py`, `tests/cart/test_order_flow.py`, `tests/cart/test_delivery_address.py`, `tests/api/test_places_proxy.py`, `tests/api/test_delivery_settings.py` |

**Not done.** Production's `GOOGLE_PLACES_API_KEY` — a manual edit to
`/opt/nokvo/.env` on the droplet, then a container restart. Until that
happens, production diners hit the retry loop on every address, forever —
watch `nokvo_address_verification_retries_total{reason="unconfigured"}`, or
just place one order after the key is set.

Suite: 2,669 passing, 21 skipped.

---

## 76. Staff sign in with Google and nothing else (2026-09-03)

§74 replaced the staff password with Google OAuth but left it as a **second**
door: `POST /api/auth/login` still checked an argon2 hash, `PUT
/api/auth/password` still let a signed-in staff member set one, and
`settings.staff_google_only` was a flag that started `False` and stayed there
until an operator flipped it. §74.5 called retiring all three "a follow-up
change, not this one." This is that change. There is no password anywhere in
this system now — not on `users`, not in any route, not in `python -m
app.promote` — and creating a superadmin is one field: an ultraadmin types an
email on the organisation's domain.

Restaurant owners are untouched. They sign in with a WhatsApp one-time code
and never had a password to begin with.

### 76.1 A flag was the wrong end state, and the fix is to have no second door

A flag that starts `False` is a promise an operator keeps by checking
`--audit` before flipping it — correct, and exactly the discipline §71.9
and §74.5 both describe, but a promise all the same: nothing stopped
`POST /api/auth/login` from answering a staff password forever if the flag
were never flipped. Deleting the route removes the thing the flag was
protecting rather than trusting the flag to keep protecting it.

`login`, `PUT /password`, `POST`/`DELETE /facebook/link`, and the helpers
that existed only for them (`_get_by_name`, `_staff_only`,
`_require_second_factor`) are gone from `app/api/auth.py`. `hash_password`,
`verify_password`, `needs_rehash`, and the argon2 dependency are gone from
`app/core/security.py`, which is session tokens only now. `users.password_hash`
is gone from the model and the column.

### ⚠️ 76.2 Making a superadmin is the intersection of two facts, never either alone

"Anyone having the organisation domain and only emails entered by ultraadmin
is given superadmin account access" is two conditions, and the whole design
is refusing to collapse them into one:

  * the domain alone would hand the console to every address the
    organisation has ever issued — a departed contractor's Workspace account,
    a shared inbox, anyone the domain admin created;
  * the ultraadmin allowlist alone — no domain check — would let a
    mistyped `@gmail.com` address be redeemed by a stranger who happened to
    register it.

`app/identity/google.py:is_org_address` checks the first; an
ultraadmin-provisioned `users` row (`google_email` set, `google_sub` null) *is*
the second — no separate allowlist table, the row is the allowlist entry.
`_google_account_for` (`app/api/auth.py`) keeps §74.4's two-step shape and
adds the domain check to exactly one of them:

  * `google_sub` already matches → sign in, **no domain check at all**. An
    account already bound is already staff; re-checking the domain on every
    return trip would mean a config typo — a domain dropped from
    `STAFF_EMAIL_DOMAINS` by accident — locks out somebody already proven,
    the exact failure §74.5 and §71.9 both built grace windows to avoid;
  * no subject bound, but the verified email matches a `google_sub IS NULL`
    row **and** is `is_org_address` → bind and sign in;
  * otherwise: the same refusal sentence every case in this function already
    used, so a stranger cannot use the difference to learn which domains this
    deployment trusts.

The domain is checked at the moment a subject BINDS — the moment privilege is
actually granted — and never again. That is the one place failing closed is
correct; everywhere else it would just be a way to lock out people who did
nothing wrong.

### 76.3 Nobody types a username any more

`POST /api/ultra/staff` used to ask an ultraadmin for a name alongside the
email — one more thing to get right, for a value nothing downstream reads
except a display column. `CreateStaffIn` is one field now.
`app/api/ultra.py:derive_username` picks the console name from the address's
local part — lower-cased, stripped to `NAME_PATTERN`'s alphabet, suffixed
`-2`, `-3`… on collision — and `python -m app.promote --create` imports the
same function rather than growing a second rule for what a derived name looks
like.

⚠️ **That also closed a repair a password used to make unnecessary.** With no
password anywhere, a staff member whose Workspace address changes — a rename,
an offboarded-and-reissued account — had no console repair at all, only
`python -m app.promote --google-email` from a machine holding database
credentials. `POST /api/ultra/staff/{id}/email` is that command's console
equivalent: it re-points `google_email` and clears `google_sub`, the same
"clears the bound subject so the next matching sign-in rebinds" rule
`--google-email` already followed, audited as `staff.reprovisioned`.

### 76.4 The bootstrap CLI keeps pace

`--set-password` and `_read_password` are gone from `python -m app.promote`.
`--create` now requires `--google-email` and validates it against
`STAFF_EMAIL_DOMAINS` the same way the console route does — an account with
no credential at all would be exactly the trap this module's own "refuses
rather than creates" rule exists to close, applied to the credential instead
of the username. The username argument is now optional: omit it and the CLI
derives one the identical way `/ultra` does, so an operator bootstrapping the
first ultraadmin from a terminal gets the same account a console form would
have produced.

`--audit` stopped being "the cutover gate" — there is no cutover left to
gate — and is now what it always read as to a human: the standing report of
who can actually sign in right now.

### 76.5 The migration found two heads, and merged them

`alembic/versions` had **two unmerged heads** going into this change —
`10eec4108bf9` (google_login, landed with §74) and `a3e17f4c82b9`
(delivery_router, landed independently the same week) — so `alembic upgrade
head` in `scripts/deploy.sh:45` was one production deploy away from failing
with "Multiple head revisions are present." Nothing had run after both, so
nothing had noticed. `9a5651f6a8ac_drop_password_hash.py` sets
`down_revision = ("10eec4108bf9", "a3e17f4c82b9")` — a merge, not a pick —
which is also the fix.

⚠️ **The drop is guarded, and the guard is `--audit` made mechanical.**
Dropping `password_hash` while a staff row has neither a bound `google_sub`
nor even a promised `google_email` would delete that account's only
credential with no repair short of production database access — precisely
the failure §74.5 and §71.9 both drew the same line against, except
irreversible where a boolean flag was not. `upgrade()` counts staff rows in
that state before touching the column and refuses outright, naming each one
and the exact `python -m app.promote --google-email` command that closes it,
rather than dropping an operator into an incident silently.

### Migration

```
cd backend && alembic heads     # one, now: 9a5651f6a8ac
```

The guard was verified directly against a raw SQLite table shaped like
`users` (id, name, password_hash, facebook_user_id, google_sub, google_email,
restaurant_id, role) rather than through the full chain — the chain has been
Postgres-only since an earlier migration started using `postgresql.JSONB`
directly, a pre-existing gap this change did not introduce and did not need
to touch to verify its own guard. A staff row with `google_sub` bound, one
with only `google_email` provisioned, and one with neither: the guard query
named only the third. Fixing it, then dropping the column, both ran clean.
Round-tripping the full 48-revision chain against Postgres remains the
verification §73/§74 already established as the pattern for a hand-written
migration; this one was not run against a live Azure database for the same
reason §65 gives.

### Verification

```
cd backend && python -m pytest -q -p no:warnings
```

**2752 passed, 21 skipped, 0 failed** (2773 collected — the progress-line-dot
method §73/§74 already used, since this pytest version prints no final
summary line under this harness's output capture). `tests/api/test_mfa_gate.py` was
rewritten wholesale onto `POST /api/auth/google` +
`POST /api/auth/google/mfa` — every case it pinned before (replay, drift,
recovery codes, grace open/expired/absent, the per-account rate limit, owner
exclusion, ultraadmin gating) still holds, driven through the two-request
shape instead of a single password POST. `test_auth_role.py`'s three
password-door tests became one: `POST /api/auth/login` is 404, the same
shape `test_there_is_no_signup_route` already used for the deleted signup
route. `test_facebook_login.py` lost its link/unlink/password sections
entirely — those routes are gone — and kept everything about owner sign-in
and token verification. `test_google_login.py` and `test_ultra.py` gained
domain-refusal, derived-name, name-collision-suffix, and re-provisioning
cases. Every staff fixture across the suite moved from `nokvo.ai` to
`nokvo.org`, matching `STAFF_EMAIL_DOMAINS`'s real default — the repo's own
examples had the wrong domain throughout §74.

`tests/security/test_repo_hygiene.py` caught the new `.env*.example` lines
directly: `STAFF_EMAIL_DOMAINS=["nokvo.org"]` in the DEVELOPMENT and
PRODUCTION templates read as a value a secret-scanning test refuses on sight,
same as any other. It is not a secret — a domain name, not a credential, the
identical case `CORS_ORIGINS` already argues — so it joins that test's `SAFE`
set rather than going blank, which is the fix `CORS_ORIGINS` itself would
need if this test were being written today.

```
cd frontend && npx tsc --noEmit && npm run lint && npm run build
```

Type-checks clean. Build completes; all 22 routes render, `/ultra` and
`/account` included. Lint reports the same 8 errors / 7 warnings across the same
files as a `git stash`-verified baseline on `main` before this change (mostly
`react-hooks/set-state-in-effect` and one impure `Date.now()` call, none in a
file this change created) — confirmed by running lint before and after these
edits and diffing the two runs, not just noting the count matched.

`promote.py`'s new behaviour — `--create` requiring and validating
`--google-email`, the derived-name path, the collision suffix, the
now-guarded duplicate-email flush, and `--google-email` re-provisioning an
existing row — was smoke-tested end to end against a disposable SQLite
database before the automated tests were written, the same way §73 verified
its own migration against a throwaway container first.

⚠️ **Not done.** `GOOGLE_CLIENT_ID`/`GOOGLE_CLIENT_SECRET` were never added to
any `.env*.example` despite §74 introducing them — added now, alongside the
new `STAFF_EMAIL_DOMAINS`, but nothing here changes whether a real Google
Cloud OAuth client exists in production; §74's own "Not done" about that is
still the current state. And the migration's guard is a refusal, not an
auto-fix: whoever deploys this still has to run `python -m app.promote
--audit` first and provision any row it flags, exactly the operator sequence
§74.5 always described — this change makes skipping that step loud (the
migration refuses to run) rather than making the step unnecessary.

---

## 77. The §76 deploy that the guard stopped, and what it was protecting (2026-09-04)

§76 shipped and then sat unshipped for a day. The deploy on 2026-09-03 at
18:16 UTC (run `33789491420`) failed at the migration step, every deploy after
it reported `skipped`, and production went on serving the 09-02 build while
`main` moved ahead. Nothing alerted, because nothing was down: `/ready` was
green the whole time, on the old code.

`9a5651f6a8ac`'s guard is what refused:

    refusing to drop users.password_hash: 1 staff account(s) have no
    Google credential at all (nihar.ultra).

⚠️ **THE GUARD WAS RIGHT, AND THE "FIX" THAT LOOKS OBVIOUS IS THE WRONG ONE.**
`nihar.ultra` (id 1, created 09-02) is the password-era ultraadmin: no
`google_email`, no `google_sub`, and — the detail that makes it worth pausing
over — the **only** row in production with a confirmed MFA credential. Sixteen
minutes after the failed deploy, `officialnokvo` (id 2) was created and
provisioned with `officialnokvo@nokvo.org` and a grace window to 09-17. Two
ultraadmins, and the guard counts both.

Provisioning `nihar.ultra` with `officialnokvo@nokvo.org` — the reflex, since
that address was already at hand — would have put the same `google_email` on
two rows with a NULL `google_sub`, which is precisely the shape
`_google_account_for`'s `scalar_one_or_none()` raises on. Sign-in for that
address would have broken at the moment it became the only way in. §76's
duplicate-email flush guards `promote.py` against this; nothing guards an
operator reaching for the address they last typed.

**What was done instead:** `python -m app.promote nihar.ultra --demote`
(role → owner). The guard counts `superadmin`/`ultraadmin` only, so demoting
cleared it without granting anything, and the row keeps its history. Then the
failed run was re-run, the migration applied, and production reached
`9a5651f6a8ac (head)`. Verified after: `POST /api/auth/login` → 404 (the route
§76 deleted is really gone), `users.password_hash` dropped, `google_sub` /
`google_email` present, both rows intact.

⚠️ **THE COST OF THAT CHOICE, STATED PLAINLY.** Production's sole ultraadmin is
now `officialnokvo`, which has **no MFA credential** and is riding a grace
window that **expires 2026-09-17**. It has also never signed in, so the
`google_sub` bind is still unproven against a real Google account. Sign in and
enrol before that date; after it, `mfa.gate` returns `blocked` and there is no
second staff row left to open a new window. `nihar.ultra` cannot help — the
column its credential lived in is gone.

### Resolved, and one still open

§75's "Not done" is closed: `GOOGLE_PLACES_API_KEY` is set in
`/opt/nokvo/.env`. §76's is closed too — a real Google Cloud OAuth client
(`515663976216-…`) is live in production and `/api/auth/google/config` reports
`ready: true`.

`STAFF_EMAIL_DOMAINS` is **not** set in production. It falls back to the
`["nokvo.org"]` default, which is why `officialnokvo@nokvo.org` binds — correct
today by coincidence of the default, not by configuration. Set it explicitly
before the first address on any other domain is provisioned.

### The staff button that did nothing at all, silently

With production on §76 and the row provisioned, sign-in still failed — and
failed **invisibly**: click "Continue with Google", the popup opens, the popup
closes, and the page is exactly as it was. No error, no spinner, no message,
and **no request to the backend at all** (the API log stayed empty across the
whole attempt, which is what ruled the server out).

Instrumenting `initCodeClient` in the live page found it in one shot:

    initCodeClient called
    error_callback: {"type":"popup_closed","message":"Popup window closed"}

⚠️ **GIS DOES NOT REPORT A CLOSED POPUP THROUGH `callback`.** It routes every
non-delivery — popup closed, popup blocked, handshake failed — to
`error_callback`, and `lib/google.ts` never passed one. So `callback` never
fired, `onResult` never ran, and therefore NEITHER `onCode` NOR
`GoogleButton`'s own "That window closed before finishing" notice ran. That
notice was unreachable code from the day it was written.

The bug hid behind a reasonable assumption, and the file even says where it
came from: *"SAME LESSON AS `lib/fb.ts`, ONE MORE TIME."* For Facebook the
assumption holds — `FB.login` really does deliver a cancellation through its
one callback as a response with no `authResponse`, so `?? null` is correct
there and `lib/fb.ts` needs no change. GIS is shaped differently, and copying
the rule across SDKs copied a guarantee that only one of them makes. The
docstring's own warning — *"two copies of a rule are two chances to fix a bug
in only one"* — turned out to be about the rule being wrong in the copy.

Fixed by passing `error_callback: () => onResult(null)`, which is what the
`onResult` contract already promised. Verified locally by opening the popup
and closing it: the notice now appears where nothing appeared before.

⚠️ **WHAT THIS DOES AND DOES NOT FIX.** It makes every failure visible; it does
not by itself make the handshake succeed. The `popup_closed` above was observed
through browser automation, which can sever the `window.opener` relationship
GIS posts the code back through — so that specific failure may be an artifact
of the harness rather than the thing a human hits. What is certain is that
before this change, a real failure and an automation artifact looked identical
from the page: both were nothing at all.

### The real cause: COOP, and a bind mount that never updated

The `error_callback` fix above made the failure visible; it did not make the
handshake work, and sign-in still failed. Two more things were in the way, and
the second is the one worth remembering.

**Cause: `Cross-Origin-Opener-Policy: same-origin`, applied platform-wide in
`deploy/Caddyfile`.** Google Identity Services returns the authorization code
by posting it to `window.opener`, and that header severs exactly that
reference. So the popup opened, consent completed, the popup closed — and
nothing was delivered. GIS reported `popup_closed`, the page never called
`/api/auth/google`, and the API log stayed empty through every attempt.
⚠️ Local dev sets no COOP at all, which is why this reproduced **only in
production** and why every local test looked fine.

Fixed by splitting it the way `Referrer-Policy` is already split, with
exclusive matchers, because this file already learned that a second `header`
directive does not reliably override the global block. The token pages keep
`same-origin` — they open no popups and carry bearer credentials in the URL.
Everything else gets `same-origin-allow-popups`, which still denies a window
handle to any cross-origin document that opens one of our pages, and gives up
only isolation from popups we open ourselves.

⚠️ **AND THE FIX APPEARED NOT TO WORK, BECAUSE IT NEVER ARRIVED.** After the
deploy succeeded, `/login` still answered `same-origin`. The file on disk was
correct; the file *inside the container* was the old one:

    disk      131:  header @notoken Cross-Origin-Opener-Policy same-origin-allow-popups
    container  88:  Cross-Origin-Opener-Policy same-origin

`docker-compose.prod.yml` bind-mounts `./deploy/Caddyfile` as a SINGLE FILE,
and a single-file bind mount resolves to an **inode**, not a path. rsync
replaces files atomically — write a temporary, rename over the original — so
every deploy leaves the container holding the old, unlinked inode. `up -d`
sees no changed service, and `caddy reload` re-reads the same stale file.
**No Caddyfile change has ever reached production since the mount was
created.** The symptom is the nastiest kind: a config provably correct on disk
and provably not in effect, which reads as "the fix didn't work" rather than
"the fix didn't arrive."

`docker compose up -d --force-recreate caddy` rebinds the mount, and
`.github/workflows/deploy.yml` now does that on every deploy. Mounting the
directory instead would fix it structurally; the explicit recreate is the
smaller change and costs about a second.

**Verified end to end**: `/login` answers `same-origin-allow-popups` while
`/h/*` and `/r/*` are unchanged, and a real sign-in as
`officialnokvo@nokvo.org` lands in `/admin/restaurants` — `user 2 bound a
google account`, `--audit` reports `bound`, `/api/auth/me` returns
`google_bound: true`. Staff sign-in works.

⚠️ Still true, and now the only thing standing: that account has **no MFA
credential** and its grace window **expires 2026-09-17** (the sign-in logged
the warning). Enrol before then — it is the sole ultraadmin.

### And one more, found by believing the report over the green check

With sign-in working, the report was still *"the page is still at /login even
after login"* — which sounded like the redirect failing. It was not. Two facts
settled it in a minute: `/api/auth/me` answered **200** with a valid
`ultraadmin` session, and the API log had **no sign-in attempt** at that time
at all. Nobody was failing to log in. Somebody was already logged in, sitting
on the sign-in form.

⚠️ **NOTHING SENT AN AUTHENTICATED VISITOR AWAY FROM `/login`.** The `/` funnel
(`app/page.tsx`) is the only session check in the routing, and it runs only for
somebody who lands on `/`. `/login` is a **static prerender** — no server
render in which to check a session — so it renders `AuthForm` for everyone,
forever. A bookmark, the back button, or a tab left open from before therefore
parks a signed-in person on a login screen, and signing in again succeeds and
returns them to exactly the same place. Reported, reasonably, as "login is
broken"; actually "login already happened".

Fixed in `AuthForm` with the same `me()` check `/` does, redirecting to **`/`
and not to a console** — `app/page.tsx` owns the staff/owner fork on purpose
(*"putting the branch in two layouts instead would mean two places for the rule
to drift"*), and this would have been the third place. It answers only "you are
signed in, leave"; `/` still answers "so go here".

The signed-out path is the one worth testing here, since a redirect guard on a
login page is how an infinite `/login` → `/` → `/login` loop gets built: the
form renders, stays put, and logs nothing.

**The lesson, for the third time in one day.** Every wrong turn in this entry
came from trusting a green signal over the person reporting the failure — a
deploy that reported success while `skipped` piled up behind it, a Caddy config
correct on disk and stale in the container, and a login "working" for a user
who could not get past the login page. Each time, the fastest route to the
truth was the same: ask what the system can prove — an API log, a header on the
wire, `/api/auth/me` — rather than what it claims.

### The 3 a.m. test failure, in code nobody had touched

The deploy for the login fixes never ran: CI failed, so the Deploy job reported
`skipped` and production stayed on the previous build. Three tests failed —
all in discovery, none in anything the commit changed:

    test_a_closed_kitchen_ranks_below_an_open_one   assert 'shut' == 'open'
    test_the_new_rail_reaches_a_kitchen_the_spine_did_not   KeyError: 'new'
    test_a_shut_paid_kitchen_still_loses_to_an_open_free_one
                                        assert ['shut-payer', 'open-free']

⚠️ **THE CLOCK WAS THE INPUT.** All three built their "closed" kitchen with
`opens_at=time(3), closes_at=time(4)` — a literal that means "shut" for 23
hours a day and "open" for one. It was 03:23 IST. The kitchen named `shut` was
open, and being also the nearest, it ranked first exactly as the ranking code
is supposed to make it. The previous CI run passed at 02:56 IST and this one
failed at 03:17: nothing changed but the hour.

`_open_now` asks the question in the RESTAURANT's zone
(`app/api/discovery.py`), and every fixture kitchen is `Asia/Kolkata`, so the
window has to be built against that clock rather than the runner's — a CI box
in UTC would have hit this at a different, equally arbitrary hour.

Replaced with `shut_window()` in `tests/discovery/conftest.py`: two candidate
windows twelve hours apart, so `now` cannot be inside both, and neither
crosses midnight — which keeps `is_open_at`'s wrap-around branch
(`app/orders/admission.py`) out of it, since a window that wraps is *open* at
both ends of the day and would have reintroduced the same bug wearing a
disguise. Checked against 120 times of day: never wrapping, never open when it
must be shut.

Suite: 2,752 passing, 21 skipped, at 03:30 IST — the hour that broke it.

### The report that was right for a fourth time: the fix was never shipped

Reported again the next morning, in the same words: sign in, and the page is
still `/login`. The redirect fix for exactly this was already written,
committed and merged to `main` — and it was **not running in production**,
because the CI failure above had held it there all night.

⚠️ **A COMMIT ON `main` IS NOT A DEPLOY, AND NOTHING IN THE UI SAYS SO.**
`deploy.yml` triggers on `workflow_run` of CI with `conclusion == 'success'`,
so a red CI does not fail the deploy — it produces a Deploy run marked
`skipped`, which is grey rather than red and reads like "nothing to do":

    completed  skipped  Deploy   main  workflow_run  33810213968  2s
    completed  failure  fix: force caddy ... redirect ...  CI  main  4m40s

Proved from the wire rather than from the workflow log, using the one thing
that cannot be mistaken — the bundle production actually serves. The deployed
`AuthForm` chunk still contained `land()` and nothing else:

    function j(){e.push("/"),e.refresh()}    # land(), present
    replace("/")                             # the redirect guard, 0 matches

`push("/")`: 1. `replace("/")`: 0. The signed-in-visitor guard was absent from
the shipped JavaScript, which is the whole symptom. (COOP was fine —
`/login` answers `same-origin-allow-popups` — because that container was
recreated by hand.)

So there was nothing left to diagnose and nothing to write: the cause was the
red CI, the cure was the clock fix above, and shipping it is what closes the
report. Backend 2,752 passed, frontend `next build` and `tsc --noEmit` clean,
all three previously-failing tests green.

**The lesson, for the fourth time and the same one.** "It is fixed" meant "the
fix is in `main`". The thing to ask was what production could prove it was
running, and a served bundle answers that in one `curl` — the same move as
reading the header on the wire and the config inside the container. Grey is
not green: a `skipped` deploy is a deploy that did not happen.

**Shipped and verified on the wire** (2026-09-04). CI green, Deploy green, and
the same bundle check that found the gap now answers the other way — the live
`AuthForm` chunk contains the guard, minified but unmistakable:

    (0,n.useEffect)(()=>{let t=!0;return(0,a.me)()
      .then(()=>t&&e.replace("/")).catch(()=>void 0),()=>{t=!1}},[e])

Checked alongside it, because this deploy was the first to run the Caddy
`--force-recreate` step automatically rather than by hand:

    /login   cross-origin-opener-policy: same-origin-allow-popups
    /h/*     cross-origin-opener-policy: same-origin
    GET /api/auth/me (no cookie)   401
    GET /api/auth/google/config    ready: true
    GET /ready                     200

The 401 is the one to keep an eye on: it is what makes the signed-out path
render the form and stay there, which is the failure mode a redirect guard on
a login page invites. Signed out, `/login` stays; signed in, it leaves.

## 78. The deadline nobody was told about (2026-09-04)

The entry above ends on an open item: the sole ultraadmin holds no MFA
credential and its grace window closes 2026-09-17. That is not a note to keep
in a README — it is a lockout with a date on it, and the account it locks out
is the one that would have to let itself back in.

⚠️ **NOTHING ON ANY DAILY SCREEN SAID SO.** `mfa.gate` returns `blocked` the
moment the window lapses — not a prompt, not a degraded session, a refused
sign-in (`app/core/mfa.py`). The only place that ever mentioned the deadline
was `<MfaCard />` on `/account`, a page staff have no routine reason to open.
So the warning was perfectly written and perfectly placed to arrive after it
was useful: read it from the account that can no longer sign in.

`<MfaBanner />` puts it where the work is — a bar above every signed-in page,
counting down, with the enrolment page one press away:

    Set up two-factor authentication — 13 days left
    Google alone is signing you in. On 17 September that stops, and this
    account will not be able to sign in until an authenticator is set up.

Once the window has lapsed it turns red and stops counting: *"The next sign-in
will be refused until an authenticator is set up."* True of a session that
outlived its own window, which is the only way to be reading it by then.

### Where it hangs, and why not in the layouts

In `AuthProvider`, above `{children}` — so above each shell's sticky nav, on
`(console)`, `(admin)` and `/account` alike. The alternative was adding it to
two layouts, and `app/page.tsx` already argued that case for the console fork:
*"putting the branch in two layouts instead would mean two places for the rule
to drift"*. Here it would have been three, since `/account` brings its own
provider. It takes `role` as a prop rather than calling `useAuth`, which would
be an import cycle through the file that renders it for one field.

⚠️ **`isStaff` DECIDES WHETHER TO ASK; THE SERVER DECIDES WHAT IS DRAWN.**
Owners are out of scope for MFA entirely (`ENFORCED_ROLES`), so the role check
skips the request for them — verified in the browser, `mfaRequested: false` on
an owner session, which is the cost `AuthProvider` was built to avoid in the
first place. What renders is `status.required` from `/api/auth/mfa`, so the
rule itself stays where it is enforced.

Not dismissible, and that is the point: dismissal lets the one person who must
act silence the reminder while the deadline it names keeps running. It ends
when the enrolment does.

### Verified in a browser, all four states

Against a throwaway SQLite database and the real API — an ultraadmin seeded 13
days from its deadline, to match the live account exactly:

    grace open, staff      amber, "13 days left", links to /account
    grace lapsed, staff    red, "The next sign-in will be refused"
    on /account            suppressed — MfaCard is the control, a banner
                           linking to the page you are reading is noise
    owner                  nothing drawn, and no request made
    after enrolling        gone; enrol + confirm through the real endpoints
                           returned enrolled: true, grace_ends_at: null

The last one is the one worth having run. `mfa_confirm` closes the window on
success — *"the weaker of the two credentials outliving its reason to exist"* —
so `grace_ends_at` goes null at the same moment `enrolled` goes true, and a
banner keyed on the window rather than on enrolment would have gone red at the
instant the problem was fixed. It is keyed on `enrolled`.

---

## 79. Onboarding becomes seven steps, and three dead fields come alive (2026-09-04)

The onboarding form was one screen: `RestaurantForm`, 590 lines, with a "Show
operating details" disclosure hiding two-thirds of it. Splitting it into steps
was asked for as a legibility change. What made it worth doing was what the
audit for it turned up.

### What the form was not collecting

`schemas/admin.py` already accepted these. `RestaurantForm` had inputs for none
of them, so **every restaurant onboarded so far has none of them**:

| field | consequence of its absence |
|---|---|
| `opens_at` / `closes_at` | `hours` is a SENTENCE — "11am – 11pm" — and nothing can read it. `app/orders/admission.py` treats a restaurant with no clock times as always open. An order at 3am was accepted without complaint. |
| `acceptance_sla_minutes` | every kitchen runs on the 20-minute default nobody chose, and that timer auto-cancels real orders |
| `max_concurrent_orders` | no kitchen has a ceiling |
| `self_delivery` + fee | the courier router is on whether or not the kitchen has a rider |

And two columns that no schema exposed at all, so **no caller could reach
them**:

- **`restaurants.business_pan`** — written by nothing, ever. The PAN *document*
  has been compulsory since the gate existed (§65), so every restaurant has the
  card sitting in private storage. A scan is not a number: it cannot be queried,
  cannot be matched against a GSTIN, cannot go on a document. The column had
  existed the whole time as a place for a value that never arrived.
- **`restaurants.flat_delivery_fee`** — on the model with its reasoning written
  out, documented in §51, and in no Pydantic model. The subsidy it describes
  could not be switched on by any caller, so a restaurant that agreed a flat fee
  silently got the metered one.

### The PAN checks itself against the GSTIN

`app/kyc/pan.py` validates shape only — five letters, four digits, one letter —
and the module says at length why it stops there. ⚠️ **The tenth character IS a
check letter and its algorithm has never been published.** Every "PAN checksum"
in circulation is reverse-engineered and they disagree with each other on real
numbers, so enforcing one would refuse a valid PAN and block a real restaurant
while the rep is standing in it. This is the opposite call from
`app/invoicing/gstin.py`, where the check digit is specified, is enforced, and
catches the transposition that would otherwise print a **different real
taxpayer's** registration on a dinner bill.

⚠️ **The fourth character is not enforced either.** It is the holder type, and
`P` means an individual — which reads wrong under a field called "business PAN"
and is not wrong. A sole proprietorship has no PAN of its own: the proprietor's
personal PAN *is* the business's, and that is the commonest shape of kitchen
here. Refusing `P` would reject the majority case.

What *does* verify a PAN is the GSTIN, which embeds it at characters 3-12. A
restaurant supplying both has handed over the same ten characters twice, so a
`model_validator` refuses a pair that disagrees — the only real check either
number gets, on a pair that both end up on a tax invoice. ⚠️ **Only when both
are in the same payload**, which is a real limit: on PATCH an absent field means
"leave it alone", so a request carrying one number cannot see the stored other,
and reading the row would make a schema depend on a session. Onboarding sends
both together, which is the moment that matters.

### The delivery question is asked once, with three answers

`self_delivery` and `flat_delivery_fee` are independent booleans meaning
genuinely different things — one switches the courier router **off**, the other
leaves it **on** and has the restaurant absorb the gap to the real quote. As two
toggles a rep can set both, which describes nothing. The wizard offers three
sentences instead, each naming who pays, and the fourth state cannot be
expressed.

⚠️ **`POST /restaurants/onboard` now enforces the self-delivery fee rule that
`update_restaurant` always had.** The switch was unreachable at creation until
the wizard started asking, so the rule only ever needed to exist on PATCH. A row
created with the switch on and the fee NULL is the exact state it prevents:
nullable means "never configured", so nothing would re-ask, and the kitchen
would deliver for an amount nobody agreed. It sits among the cheap refusals,
before Meta is called — the code is single-use, and spending it on something
answerable offline costs the owner another trip through the popup.

### The steps, and why the draft is mirrored to sessionStorage

    1 Business    trading + legal name, address, PAN, GSTIN, cuisine, tags
    2 Place       location, opens/closes, timezone, prep time, radius
    3 Money       fees, tax, the three-way delivery question, SLA, ceiling
    4 People      owner's number, shop's number, support contact, cover photo
    5 Plan        unchanged
    6 Documents   unchanged
    7 Connect     Embedded Signup — still the only thing that writes anything

⚠️ **Still one act.** Nothing is written until Meta returns a code, so an
abandoned popup leaves no half-restaurant. The steps are a way of ASKING, not
stages of a save, and the whole draft is posted in one call.

⚠️ **Which is why `persist.ts` exists.** That design is right and it means the
browser is the only place twenty minutes of a restaurant visit lives. Survivable
as one screen; not as seven, on a restaurant's patchy wifi, in front of the
owner. sessionStorage and **not** localStorage — the draft dies with the tab,
because the next thing that happens on a rep's laptop is onboarding a *different*
restaurant, and a stale draft seeding somebody else's details is worse than
retyping. It also keeps one business's PAN out of another rep's browser profile.

⚠️ **A restored draft drops staged document handles older than two hours**
(`app/kyc/staging.py:TTL`) and sends the rep back to step 6. A dead handle is
refused cheaply, before Meta is called, so nothing is lost — but it is refused on
the *last* step, after the owner has been walked back to the laptop, and the
screen would until then have said "✓ Uploaded".

Only four things block: a name, a plan, and the two required documents. Steps
1-4 can be walked past empty; what is refused is a value that was **entered and
is wrong**, caught on the step where it was typed rather than four screens later.

`RestaurantForm` is untouched and still serves the edit page — the wizard is
create-only.

### Verified

`2784 passed, 21 skipped` (from 2752 — 32 new, in `tests/kyc/test_pan.py` and
`tests/api/test_restaurant_identity.py`). Frontend `tsc --noEmit` clean,
`next build` clean, `eslint` clean on every new file.

---

## 80. The marketplace becomes the landing page (2026-09-04)

> ⚠️ **REVERSED BY [§85](#85-the-front-door-becomes-the-kitchens-page-2026-09-04).**
> `/` is the page that recruits restaurants and the marketplace is back at
> `/dine`. The reasoning below still stands on its own terms — it is why the
> redirect was a 307, which is the only reason §85 was shippable.

`dine.nokvo.org/` was an auth funnel: a "Loading…" screen that called `me()` and
bounced you to a console or to `/login`. The marketplace — the thing the domain
is named after — was one path further in, at `/dine`. The front door now serves
it.

| path | before | after |
|---|---|---|
| `/` | auth fork → console or `/login` | **the marketplace** |
| `/dine` | the marketplace | 307 → `/` |
| `/home` | — | the auth fork, moved |

### A route group, not the root layout

The marketplace has a layout of its own: the aurora, the grain, the Instrument
Serif display face, `viewportFit: "cover"` for notched phones. ⚠️ **None of that
could move up into `app/layout.tsx`**, which wraps every route in the product —
the console, the admin screens, the rider page and the tracker would all have
been painted with it. So `/` is served from `app/(dine)/`, a route group whose
parentheses contribute nothing to the URL and whose layout therefore wraps `/`
and only `/`. Verified: `/login` renders with plain console chrome, no aurora.

### Why the fork moved instead of sharing `/`

The obvious alternative — keep the fork at `/`, show the marketplace to
signed-out visitors and redirect everyone else — was rejected. Answering "which
console?" means asking the server who you are, and ⚠️ **the marketplace is
deliberately the one surface that never does**: `app/core/ratelimit.py` states
it outright, that a diner "arriving at `/dine` has not signed in and must not
have to". Putting a session probe on the busiest public path in the product, to
save a redirect for somebody who is already bookmarked into their console, is
the wrong trade.

⚠️ **So a bookmark of `/` now opens the marketplace, for owners and staff too.**
That is the intended consequence rather than an oversight. Both NavBars link to
`/orders` and `/admin/restaurants`, which is where the bookmarks people actually
use already point, and `AuthForm` now lands on `/home` after both the WhatsApp
and the staff-Google paths. `/home` remains the single place that decides which
console a role belongs in — the rule §76 was careful not to let drift into a
third location.

### `/dine` cannot simply stop existing

Links to it are already out in the world and nothing can recall them:

    app/platform_bot/links.py    the discovery bot sends one over WhatsApp
    app/orders/notify.py         one goes in a cancellation message
    app/catalog/product.py       `…/dine?r=<slug>&i=<slug>` on every product
                                 pushed to Meta's catalog

⚠️ **307, not 308.** A permanent redirect is what SEO would prefer and it is the
wrong trade: browsers cache one hard and effectively forever, so shipping it
would make `/dine` unusable for every visitor who had hit it once, *even after a
revert*. The hop costs nothing and stays reversible. Next carries the query
string over automatically, which is what keeps the catalog's `?r=&i=` intact —
verified: `/dine?r=spice_route&i=chicken_biryani` → `/?r=spice_route&i=chicken_biryani`.

⚠️ **The backend generators still emit `/dine`, on purpose.** Rewriting
`product_link` would change `content_hash` for every product in the catalog and
re-push the lot into Meta's budget of 100 batch calls an hour — to save one
redirect. The redirect exists precisely so they do not have to change.

### Verified

`/dine` → 307 → `/` with the query string intact; `/` renders the marketplace
with its serif, aurora and location gate; `/home` forks to `/login` with no
session; `/login` renders unstyled by the dine layout. `tsc --noEmit` clean,
`next build` clean, backend `2784 passed, 21 skipped` (untouched).

---

## 81. The bot snooze was never going to fire (2026-09-04)

The task was one line: subscribe the app to `message_echoes` and
`smb_message_echoes`, because §72's ten-minute snooze cannot work until Meta
sends them. Checking the app first turned up **three** reasons it would not
have worked, and the field subscription was the least of them.

### 1. `smb_message_echoes` was already subscribed

App `1380264684311808`, topic `whatsapp_business_account`:

    messages · account_update · history · smb_app_state_sync · smb_message_echoes

Half the instruction was already done, and it is the half that matters. §72 is
about *the owner answering a diner by hand in the WhatsApp Business app* — that
is Coexistence, and Coexistence is `smb_message_echoes`. `message_echoes` is a
Cloud API business sending through the app it is registered to, which for NOKVO
is mostly **our own sends**, already deduplicated against `BotSentMessage` in
`handle_echoes`. It is worth having; it is not what unblocks the snooze.

### 2. The callback URL points at a dead ngrok tunnel

    subscribed:  https://shindig-vigorous-aside.ngrok-free.dev/…
    production:  https://dine.nokvo.org/api/webhooks/whatsapp/meta

The ngrok host answers `ERR_NGROK_3200` — tunnel not found, no agent running.
Production answers `403` to a wrong-token GET and an unsigned POST, which is the
app correctly rejecting them: it is alive and would work.

⚠️ **So no Meta webhook is reaching production at all** — not echoes, not
inbound diner messages. An app has ONE callback URL and every event for every
subscribed WABA goes to it. This is not §2's trap 1, which is a registered
callback with an unsubscribed WABA; it is the inverse — the WABA subscription is
fine and the destination is a laptop that is not switched on. Almost certainly
set for an Embedded Signup test (which needs HTTPS on an allow-listed domain)
and never set back.

**Not fixed here.** Repointing it needs `WHATSAPP_VERIFY_TOKEN`, because Meta
re-runs the verification handshake against the new URL.

### 3. The parser read the wrong key, and the tests agreed with it

⚠️ **The echo array is at `value["message_echoes"]` even when `field` is
`"smb_message_echoes"`.** Meta's own reference shows the mismatch twice, in its
syntax block and again in its worked example:

```json
"value": { "metadata": { … }, "message_echoes": [ … ] },
"field": "smb_message_echoes"
```

`iter_echoes` read `value[field]`. On the Coexistence path that is
`value["smb_message_echoes"]`, which does not exist, so it yielded nothing —
no error, no log, just a bot that keeps talking over its own owner. Proved
against the real shape before and after:

    OLD  value.get(field) -> None
    NEW  iter_echoes      -> ['wamid.OWNER1']

⚠️ **AND THE SUITE PASSED THE WHOLE TIME, WHICH IS THE REAL LESSON HERE.**
`echo_envelope` in `tests/channels/test_bot_pause.py` built the array under the
change's `field` — so the fixture agreed with the parser instead of with Meta,
and nine tests asserted confidently about a payload that never arrives. A test
written from the same misreading as the code tests nothing. The fixture now
produces Meta's shape and four tests pin it, including one asserting
`"smb_message_echoes" not in change["value"]`.

`iter_echoes` now reads `ECHO_KEY` with a fallback to `value[field]`. The
fallback is belt-and-braces on purpose: dropping an echo means the bot talks
over an owner mid-conversation, and tolerating both shapes costs one `or`.

### `message_echoes` was refused

`update_fields` returned *"You could not subscribe to some of the fields
requested due to a permissions error."* Not an approval problem —
`devtools_app_review privileges` reports both `whatsapp_business_messaging` and
`whatsapp_business_management` as `access_level: advanced`,
`grant_status: DEVOPS_APPROVED`, `is_live: true`. Still to be run down in the
dashboard; §2's trap 2 says not to trust that MCP surface without checking.

### App Review is approved, and §1 said otherwise

`submission_status: ACTIONED`, `is_approved: true`, `is_pending: false`,
submitted **2026-08-16**, **review completed 2026-08-26**. §1 had carried
`PENDING` for nine days after the fact; it now reads `APPROVED`. ⚠️ Worth
confirming in the dashboard for §2's trap-2 reason, but two independent actions
agree and the privileges above are consistent with it. If it holds, §6's
"only after App Review is approved, cut the Meta webhook over from `webhook.py`"
is now unblocked — and item 2 above is the first step of doing it.

### Order of operations

Fixing the field without the callback changes nothing observable. Fix the
callback first, then add the field, then confirm a real echo lands.

### Verified

`2788 passed, 21 skipped` (from 2784 — 4 new). The parser fix is proved against
Meta's documented shape rather than against our own fixture.

---

## 82. The money step asks two questions instead of five (2026-09-04)

§79's money step offered a three-way delivery choice, a delivery fee, a minimum
order, a tax rate, an acceptance SLA and a concurrency ceiling. Four of those
were not decisions anybody should be making with a rep standing over them.

### Tax is not a question

GST on restaurant supply is 5%. `Restaurant.GST_RATE` is now the one definition
and **the column defaults to it**, so nothing is typed and nothing can be
typo'd onto a filed tax invoice.

⚠️ **The default used to be 0, which is why this is a column default and not a
literal in the console.** Deleting the input alone would have created every new
restaurant on 0% tax — silently, and visibly only on a diner's bill. It stays
settable by PATCH: a real exception must be fixable without a deployment, and
`invoices.tax_rate_percent` snapshots whatever was true at issue time anyway.

### The minimum order is gone, the column is not

Its default of 0 already means "no minimum", which is the right answer for a
kitchen nobody asked. The settings page can still set one.

### Two answers, not three

`pidge` or `in_house`. The middle option — a courier with the restaurant
absorbing the difference — is `flat_delivery_fee`, a real subsidy (§51) and not
something to sign a kitchen up to on a form they are trying to get through. It
stays reachable by PATCH. There is deliberately **no delivery fee input for
`pidge`**: the courier prices each trip and the diner pays the quote, so a fee
typed here would either be ignored or become that subsidy by accident.

### ⚠️ The wallet cannot work the way it was asked for

The request was that choosing third-party should "top-up the delivery wallet
which will directly top-up pidge wallet". §73.1 already settled that it cannot:

> *"Pidge publishes no recharge API — topping up is a dashboard action, amount,
> payment type, Recharge — so nothing here can automate it."*

§73.1 also records that the NOKVO-custodied version of this was **considered and
rejected**, because the restaurant's money would reach NOKVO's account first.
Two smaller obstacles compound it: `/api/wallet/topup` and
`/api/delivery/partner` are both tenant-scoped, and the restaurant does not
exist until the Meta signup on the last step — so there is nothing to attach
money to mid-wizard even in principle.

Confirmed with the requester, §73's model stands: the restaurant owns and funds
its own Pidge account, NOKVO stores only credentials to book with. The step
therefore **states the obligation rather than pretending to discharge it** — an
unfunded restaurant looks connected and fails on its first order, so saying so
is the whole job.

### A staff route, because the owner's one 409s at a rep

The finish screen now attaches the Pidge account while the owner is still there.
It could not use `PUT /api/delivery/partner`: that resolves its tenant through
`RestaurantId`, which reads `user.restaurant_id`, and **a NOKVO staff account
has none** — the same reason `app/api/places.py` refuses that dependency. So
`PUT /api/admin/restaurants/{id}/delivery/partner` exists, scoped by path id and
`SuperAdmin`.

⚠️ **It is the same function, not a second copy.** `courier.connect_pidge` was
extracted and both routes call it, so §73.4's probe-before-write rule cannot
drift between them; a test asserts the 400-with-nothing-stored on the admin
route and thereby on the owner's.

### Two things that came free

- **Pidge's coverage fields were being thrown away.** Its create-order refuses
  without city, state and pincode (§54) — and Google returns all three in the
  same `PlaceDetails` the coordinates come from. The location step now keeps
  them and the finish screen prefills them.
- **A saved draft can name a delivery mode that no longer exists.** A rep
  mid-onboarding when this shipped has `courier_actual` in sessionStorage, and
  the restore's spread would carry it past the type system into a radio group
  with nothing selected — a step that cannot be completed and gives no reason
  why. `persist.load` now falls back to the default.

### ⚠️ A test that only passed while a paid dependency was broken

Fixing the billing in [§83](#83-the-address-field-that-was-never-a-text-box-2026-09-04) made `test_unconfigured_key_returns_an_empty_list_not_a_500`
fail. It had asserted "the key is unset in the test environment by default" and
relied on it — but `Settings` loads `backend/.env`, so on any developer machine
with a real key **that test called Google, over the network, on a billable
API**. It passed for its whole life because the key was being refused, and a
live 403 and a missing key produce the same answer. The moment billing worked it
started returning real Bombay addresses. The key is now blanked explicitly.

### Verified

`2800 passed, 21 skipped` (from 2790). Frontend `tsc`, `eslint` and `next build`
clean. Both branches of the step rendered in a browser: the Pidge branch shows
the funding notice and no fee input, the in-house branch swaps in the ₹30-capped
fee.

---

## 83. The address field that was never a text box (2026-09-04)

Reported as: *"this 'Where is it?' should be powered by google autocomplete"*.
It already was. `PlaceStep` renders `PlacesAutocomplete`, which proxies Google
Places (New) through `/api/places/autocomplete`. It behaved like a plain text
box because **Google was refusing the key**, and nothing anywhere said so.

### Three wrong theories, in order

| theory | verdict |
|---|---|
| Not wired to Google | ✗ — it always was |
| Key IP-restricted to the droplet's egress (`config.py:568` says to do exactly that) | ✗ — the key has **no** IP restriction at all |
| Places API (New) not enabled, or the key restricted to the legacy API | ✗ — enabled, and `places.googleapis.com` is in the key's API targets |
| **Project billing closed** | ✓ |

```
project plenary-cat-507505-c8   billingEnabled: false
account 012B4B-263DD6-AB824F    open: false
account 01F84D-4A2670-8AE9A9    open: false
```

Places API (New) is paid, and a project with no active billing gets
`403 PERMISSION_DENIED "The caller does not have permission"` — a message that
distinguishes none of the four causes above. ⚠️ **And because the key was never
IP-restricted, production was broken identically**, not just local: every
restaurant onboarded while billing was closed has no coordinates, so it cannot
be found by "near me" and `app/chat/address.py:too_far` skips its radius check
entirely. Worth a `SELECT count(*) FROM restaurants WHERE latitude IS NULL`.

A firewall edit was made mid-diagnosis on the IP theory —
`doctl compute firewall remove-rules … ports:22` — which was chasing the wrong
system entirely. The DigitalOcean firewall governs **inbound** traffic to the
droplet; the 403 was on an **outbound** call to Google, against a key with no IP
restriction. It bought nothing and removed the operator's own SSH address.

### ⚠️ The failure was invisible, and that was the real defect

`Places._request` collapses every Google failure into `None` and `suggest()`
turns that into `[]`. That is right for the diner path and its docstring says
so — an outage must degrade an address flow, never fail an order. The console
inherited the silence: `PlacesAutocomplete` renders its dropdown only when
`suggestions.length > 0`, so **a refused key, a network failure and a genuine
no-match all drew nothing at all**.

`suggest_or_none()` now distinguishes them — `None` is "the lookup failed", `[]`
is "Google knows of no such place" — and `suggest()` is a thin wrapper over it,
so the diner path's never-raise contract is untouched. `AutocompleteOut` carries
`available`, and the component renders three outcomes with tone: a refused key
in red, a no-match as a neutral hint, unreachable in red. A test pins the pair,
because `{suggestions: [], available: true}` staying distinguishable from
`{suggestions: [], available: false}` is the whole fix.

### Verified

After linking the project to the reopened `01E680-05C1EC-9D4546`:

    5 suggestions for "Paradise Biryani Secunderabad"
    details → Sarojini Devi Rd, Ramgopalpet, Secunderabad, Telangana 500003
    coords  → (17.4417141, 78.4872154)

Both halves — autocomplete and the details call that resolves the coordinates
`PlaceStep` actually stores.

---

## 84. A landing page for restaurants, and the form behind it (2026-09-04)

`dine.nokvo.org` had one public surface and it sold dinner. Every restaurant
onboarded so far arrived because a rep found them — `POST /api/admin/onboard`
([§7](#7-first-build-restaurant-console)) is reached from `/admin/restaurants/new`
and needs a staff session, so there has never been a way for a kitchen that
heard about us to say so. `/partners` is that page, and `POST /api/join` is the
only route in the product a stranger can WRITE to.

### The lead is not a restaurant

`partner_leads` is its own table with no foreign key to `restaurants` in either
direction. A `Restaurant` row has a slug, a plan, KYC documents, a WhatsApp
number and a console someone signs into; none of that exists when an owner
fills in a form, and creating a stub to hold seven fields would put rows into
the tenant table that no onboarding ever completes — **visible to
`/api/discovery`, counted by every admin list, indistinguishable from a real
kitchen that stalled halfway**. A lead that onboards is recorded by moving
`status` to `onboarded`, not by linking rows: one owner submits for two
outlets, a rep onboards a kitchen that never filled the form in, and a declined
lead has to survive with its reason intact.

⚠️ **The phone is canonicalised, everything else is stored as typed.**
`app/identity/phone.py` for the reason [§41](#41-no-owner-had-ever-signed-in)
gives. Unlike its other callers this one REFUSES an unusable number rather than
storing what it got: a login form must answer identically for nonsense so it
leaks nothing, and this form has the opposite duty — a lead nobody can call is
worthless, and the person who could still fix it is standing at the form.

### `/api/join`, not `/api/partners`

⚠️ **`partner` already means something else here, four times over, and none of
them are a restaurant:** `delivery_partners` are a kitchen's own riders,
`/api/delivery/partner` is a courier account, `/api/admin/restaurants/{id}/partners`
is Pidge. A fifth meaning on the same word would be read wrong by whoever
arrives next. The public form posts to `/api/join`; the staff list is
`/api/admin/leads`, beside the rest of the cross-tenant surface.

### The only unauthenticated write in the product

Everything else public either reads (`/api/discovery`), or carries a token that
IS the credential (`/api/track`, `/api/history`, `/api/terms`). This takes a
body from a stranger, so `tests/api/test_route_authz.py` — which fails any new
route that is not argued for in its `PUBLIC_PREFIXES` list — carries the
argument: the owner has no account because **the account is what they are
applying for**, so there is nothing to authenticate with.

The brakes are structural rather than credential-shaped:

* `app/schemas/partner.py` bounds every field and sets `extra="forbid"`.
* `SlidingWindow(3, 60s)` per address, and a `Ceiling(60, 1h)` across everyone
  — checked second, and only for requests the per-client window already
  allowed, so one abuser cannot spend the shared budget faster than their own
  limit lets them.
* ⚠️ **A resubmission inside 24h updates the existing lead and answers
  identically.** Partly because a double-tapped button is one kitchen and a rep
  calling the same person twice is the visible cost of pretending otherwise —
  but mostly because `received: true` either way is what stops the endpoint
  being a lookup table: it cannot be used to ask whether a number is already in
  our database. The update never touches `status` or `rep_notes`, so an owner
  resubmitting cannot drop a lead back into an inbox a rep has already emptied.

`Ceiling` gained a `reset()` to match `SlidingWindow`'s, for the reason that
one already documents: both are process-global, tests are not, and the first
suite to spend the budget makes every later one fail with 429.

### The migration merged two heads again

⚠️ `alembic/versions` had **two unmerged heads** going in — `9a5651f6a8ac`
(drop_password_hash) and `b8d51f2ac407` (pending_quote, branched off
`a3e17f4c82b9` before that merge landed) — so `alembic upgrade head` in
`scripts/deploy.sh` was one deploy away from "Multiple head revisions are
present", exactly as in [§76.5](#765-the-migration-found-two-heads-and-merged-them).
Nothing had run after both, so nothing had noticed.
`d4c1b7e05f83_partner_leads.py` sets
`down_revision = ("9a5651f6a8ac", "b8d51f2ac407")`.

`status` is a CHECKed VARCHAR (`native_enum=False`), not a Postgres enum type:
a native enum makes every future status a `CREATE TYPE`/`ALTER TYPE` dance for
the same guarantee. `daily_orders` is a plain string for the opposite reason
from `status` — it is a label a human reads and a marketing guess that will be
re-cut after the first fifty leads, where `LeadStatus` is a state machine the
code branches on.

### The page

A third register, and deliberately not the second one. `/` runs warm because it
is selling dinner; this page asks an owner to move their ordering onto software
they have never seen, and warmth is the wrong argument for that. It is
**monochrome — white, grey and black, no accent hue at all**. Emphasis is
carried by VALUE: one solid black band between two near-white sections, the key
word of the headline at full ink against the rest at 66%, the guest's chat
bubbles black against glass. A page with an accent colour has an easy way to
point at things; a page without one has to be composed.

⚠️ **THE BAND CARRIES PROVENANCE AND NOTHING ELSE.** It first held four facts,
two of them ours rather than theirs — "Platform · Meta Tech Provider" and
"WhatsApp Business API · Approved · Aug 2026". Both are real
([§1](#1-status)) and both were removed: a restaurant owner reading this is
deciding whether to trust a stranger with their evening service, and a platform
certification they have never heard of is not what answers that. Where being a
Tech Provider actually matters to them — **the number stays theirs** — it is
said in the "what you get" grid, in those terms. What is left is `Built in
Hyderabad` and `By NOKVO AI LLP`, left-aligned against a lot of black rather
than stretched across four columns: a band that spreads two items edge to edge
reads as a row that lost something.

**The brand artwork, and two ways through to the marketplace.** The header
carries `NokvoLockup` at 17px — the same component and height the console
NavBar and the admin bar use — rather than the wordmark set in the display
face. ⚠️ It is deliberately **not** wrapped in an `<h1>` the way
`app/(dine)/page.tsx` wraps the same artwork: there the lockup IS the page's
heading, here the heading is the hero line, and a second `<h1>` leaves a screen
reader with two competing titles for one document. The artwork is
silver-on-transparent, drawn for a dark ground, and `.nokvo-art` inverts it on
a light one — which is exactly what this page needs, since its ground flips
with the reader's theme. Verified on both.

The diner-facing marketplace at `/` is reachable from the header ("The
marketplace", hidden below `sm` so the bar does not crowd) and from the footer
("See the marketplace"). `next/link` in both places: it is a route in this app,
not an outbound URL. A restaurant owner wants to see the thing their kitchen
would appear in, and it is the most persuasive object we have.

Its own layout at `app/partners/`, for the reason `app/(dine)/layout.tsx`
gives — a real path segment, so a plain nested layout is enough and the
route-group trick is not needed. Zen Old Mincho over Zen Kaku Gothic New,
`next/font` self-hosted, latin subset only (these are Japanese families and the
full character set is megabytes). Four client islands: the header's scroll
flag, the ambient parallax, the conversation that plays itself, and the form.
Everything else is a server component, because static copy has no business
crossing that boundary.

### Three bugs the browser found that nothing else would have

⚠️ **1. Lightning CSS silently deleted every `backdrop-filter` on the page.**
Written as the standard property followed by a hand-rolled
`-webkit-backdrop-filter`, Tailwind v4's compiler collapses the pair and keeps
**only the prefixed one** — which Chrome does not read. The delivered
stylesheet had a blur no browser on the targets list could see, so every glass
panel rendered as a flat tinted box: no error anywhere, and
`CSS.supports('backdrop-filter', …)` answering `true` the whole time. **Write
`backdrop-filter` alone and let the compiler generate the prefixes.**

⚠️ **2. The hero's own call to action rendered at `opacity: 0`.** The scroll
reveals run with `rootMargin: "0px 0px -12%"` so a section announces itself
just before it is fully in view — right for a section being scrolled to, wrong
for the first screen. At a 798px viewport the buttons sat at 718px, below the
shrunk root's 702px edge, and stayed invisible for any reader who did not
scroll. `Reveal.tsx` now reveals whatever is inside the real viewport at mount
as a load sequence and gives the observer only what is genuinely below the fold.

⚠️ **3. The header did not hide what scrolled under it.** At `--kitchen-glass`'s
5% white a section heading passed straight through the bar and collided with
the wordmark. The bar is now a tint of the PAGE (`--kitchen-bar`, 72% of
`--kitchen-paper`) rather than a white wash: a panel only has to look like
glass, a fixed header has to stay readable with the whole page moving beneath it.

Related: the reveal's hidden state is server-rendered with a `<noscript>`
override rather than a class set on mount. A flag written by script means the
page paints visible, is blanked when the flag lands, and fades back in — a
flash on every load, worst on the fastest connections.

### Verified

`2823 passed, 21 skipped` (was 2784 — 19 new tests in
`tests/api/test_join.py` plus the authz sweep's new routes). `alembic heads` →
one, `d4c1b7e05f83`; the migration's DDL compared column-by-column against the
model, no drift. `tsc --noEmit` clean, `next build` clean with `/partners`
prerendered static, `npm run lint` unchanged from its pre-existing baseline
(17 problems, none in the new files). Both themes read in Chrome; the volume
select correctly disappears rather than breaking the form when
`GET /api/join/options` cannot be reached.

---

## 85. The front door becomes the kitchens page (2026-09-04)

[§84](#84-a-landing-page-for-restaurants-and-the-form-behind-it-2026-09-04)
built `/partners` beside a marketplace that had just moved to `/`
([§80](#80-the-marketplace-becomes-the-landing-page-2026-09-04)). That is now
inverted: **`/` recruits restaurants and `/dine` is the marketplace again.**

| path | §80 | now |
|---|---|---|
| `/` | the marketplace | **the kitchens page** |
| `/dine` | 307 → `/` | **the marketplace** |
| `/partners` | the kitchens page | 307 → `/` |
| `/home` | the auth fork | unchanged |

### The move costs nothing because §80 shipped a 307

⚠️ **Every `/dine` link the backend emits now resolves directly again, and the
generators never changed in either direction.** `app/platform_bot/links.py`
sends one over WhatsApp, `app/orders/notify.py` puts one in a cancellation, and
`app/catalog/product.py` writes `…/dine?r=<slug>&i=<slug>` into every product in
the Meta catalog. §80 left all three emitting `/dine` rather than rewriting
`product_link` — which would have changed `content_hash` for every product and
re-pushed the lot into a 100-calls-per-hour budget — and that decision is what
makes this reversal a directory rename instead of a migration.

⚠️ **The 307-not-308 call in §80 is the other half.** A permanent redirect is
what SEO would have preferred; browsers cache one hard and effectively forever.
Had `/dine → /` shipped as a 308, every browser that hit `/dine` once would
still be sending itself to `/` today, and moving the marketplace back would
have been unshippable without a cache-busting path. The hop was reversible
precisely because it was declared temporary, and it has now simply been
deleted.

`/partners` gets the same treatment for the same reason — it served the page
for one day, a bookmark or a link in a message costs one line to honour, and
307 keeps it reversible.

### The route group moves with the front door

`app/(dine)/` → `app/dine/`, and `app/partners/` → `app/(kitchens)/`. The
parentheses are not decoration: a route group contributes nothing to the URL,
which is the only way a layout can wrap `/` and nothing else. So the trick
follows whichever surface is at the root, and the surface that has a real path
segment gets a plain nested layout. Neither can be `app/layout.tsx`, which
wraps every route in the product — the aurora and serif of one, the light field
and mincho of the other, would be painted across the console, the admin
screens, the rider page and the tracker.

`components/partners/` → `components/kitchens/` with it. §84 argued that
`partner` already means four other things here and none of them is a
restaurant; with the route no longer `/partners` either, the directory was the
last place the wrong word survived.

### The band stops listing facts and becomes the way through

The discovery link was a quiet one in the header and another in the footer.
It is now the black band, full width, mid-page: **"See the kitchens already on
it."** set in the display face over a line explaining that the marketplace is
where a guest who has never heard of them finds them — and that it is what
their own listing will look like from the other side. The whole band is the
link rather than a button inside it; a target that size should not ask anyone
to aim.

⚠️ **What it displaced was a duplicate.** The band held `Built in Hyderabad`
and `By NOKVO AI LLP`, and the footer three screens below already reads
"NOKVO Dine · a product of NOKVO AI LLP, Hyderabad, Telangana". The page's only
full-bleed black was being spent restating the colophon. The marketplace is the
one claim on that page a restaurant owner can go and check for themselves,
which is what earns it. `--kitchen-invert-hover` was added for the hover state:
a step up in lightness rather than a tint, because there is no hue on this page
to tint with.

### Verified

`/` renders the kitchens page (title "NOKVO Dine for Kitchens"); `/dine`
renders the marketplace with its aurora and location gate; `/partners` → 307 →
`/`; the band navigates to `/dine`; and
`/dine?r=spice_route&i=chicken_biryani` — the exact shape
`app/catalog/product.py` writes — renders directly with its query string intact
and **no redirect hop**, which is the case §80 had to verify through one.
`tsc --noEmit` clean, `next build` clean (`/` and `/dine` both prerendered
static, `/partners` gone from the route table because it is a redirect now),
`npm run lint` unchanged at its pre-existing baseline, backend untouched.

⚠️ **`.next/` had to be deleted before the build would typecheck.** The
generated route-type validators in `.next/dev/types/` and `.next/types/` still
named `app/(dine)/page.js` and `app/partners/layout.js`, and `next build`
typechecks them — so a directory rename fails the build with four `TS2307`s
about modules that are supposed to be gone. It is stale cache, not a code
error; `rm -rf .next` is the fix.

---

## 86. The policies, and the consent that was resting on one (2026-09-04)

Five documents were missing, and one of them was load-bearing for a feature that
was already switched on.

| Document | Path | Status |
|---|---|---|
| Restaurant Terms of Service | `/terms` | **already existed** — v1, §71, untouched |
| Customer Terms of Service | `/legal/customer-terms` | new |
| Customer Privacy Policy | `/legal/customer-privacy` | new |
| Customer Data Deletion Policy | `/legal/customer-deletion` | new |
| Restaurant Privacy Policy | `/legal/restaurant-privacy` | new |
| Restaurant Data Deletion Policy | `/legal/restaurant-deletion` | new |

### ⚠️ `taste_graph_enabled` was True against a policy that did not exist

`app/core/config.py` held the requirement in a comment for weeks — cross-restaurant
sharing "stays off until the privacy policy the App Review submission points at
describes preference sharing between businesses" — and §62 flipped it to True
when consent moved to checkout. But `policy_url` was `""`, and
`app/chat/flow.py` fell back to `https://nokvo.com/terms`: a link, beside a
required tick reading "I accept the Terms and Privacy Policy", to a document
that says nothing about preference sharing at all.

§26 makes the consent **text** the agreement. So the tick was resting on a page
that did not carry the agreement it was collecting.

`app/legal/customer-privacy/v1.md` §5 exists for this specifically: the two
tiers, what crosses (a taste — "prefers mild") and what never does (orders,
spend, where you ate, which restaurants, address, name), that the second box is
never pre-ticked, and that widening what is shared bumps `CONSENT_VERSION` and
invalidates every earlier agreement rather than stretching it.

⚠️ **Two tests now assert that content**, and they are not documentation tests.
`test_the_privacy_policy_describes_cross_restaurant_sharing` is what stops the
flag being lawful on Monday and not on Tuesday because somebody tidied a
markdown file.

### `POLICY_URL` became a path, resolved at render

It was read raw into the Flow. Now it defaults to `/legal` and
`app/legal/__init__.py:policy_link()` makes it absolute against
`PUBLIC_BASE_URL`.

⚠️ **A hardcoded `https://` default is the shape that eventually sends a
production diner to a test deployment's policy** — the same class of mistake
`public_base_url` exists to prevent for webhook callbacks. An absolute
`POLICY_URL` is still honoured, for publishing the policies off this deployment.
`policy_link()` never returns a bare path: an `EmbeddedLink` to one opens
nothing while looking exactly like a working control, directly above a required
consent tick.

It points at the **index**, not at one document, because the tick says "Terms
**and** Privacy Policy" — two documents, one link.

### Published, not signed

`app/api/legal.py` is a second router rather than more routes on `terms.py`, and
the line is whether a document is **accepted**. The restaurant agreement has a
token link, a single-use acceptance and a row naming who signed what and when;
these five are published, versioned and read. Folding them together would have
meant one router where half the routes mint acceptance links, and
`CURRENT_VERSION` meaning two different things.

The restaurant agreement is **not** re-served under `/legal` — two routes
returning the same contract from different modules is how two copies start to
disagree. `/legal` links to `/terms` instead, and a test asserts
`GET /api/legal/terms` is a 404.

⚠️ **The restaurant ToS was deliberately not rewritten.** It is v1, restaurants
have accepted it, and `terms_acceptances` records the version each of them
agreed to. Editing v1 in place would silently change what those signatures
refer to; a v2 would be correct but forces re-acceptance by every restaurant, so
it is a commercial decision rather than a drafting one.

### `DOCUMENTS` is hand-written, not a directory listing

A document goes live because somebody added it to the tuple, not because a file
landed in a folder. That is the difference between publishing and deploying —
and `test_every_document_loads` catches the reverse mistake, an entry with no
file behind it, which is a 503 in production and a dead link in a Flow.

### The Markdown renderer had to grow, exactly as it predicted

`components/Markdown.tsx` said: *"If the document grows a table, this needs to
grow with it; a clause nobody can read is worse than an ugly one."* The policies
grew three things it could not render:

1. **Tables.** The privacy policies use them for what is collected and who it
   goes to, the deletion policies for retention periods — the rows a reader is
   most likely looking for. They rendered as pipe soup.
2. **Fenced blocks.** §5.2 shows the two consent tickboxes as a diner sees them
   at checkout — the passage the whole cross-restaurant consent rests on — and
   the fence collapsed into a paragraph with stray backticks through it.
3. ⚠️ **Same-origin links.** The href allowlist was `http(s):` and `mailto:`
   only, so every `[Privacy Policy](/legal/customer-privacy)` cross-reference
   rendered as **dead plain text**. The allowlist now takes a leading `/` — but
   not `//`, which is protocol-relative and leaves the site. One slash cannot be
   a scheme; two can be anywhere.

The `javascript:` guard the allowlist exists for is untouched.

### What is deliberately not promised

Both deletion policies name what cannot be erased and why, rather than promising
erasure that would be broken the first time somebody asked:

- **Tax invoices** — GST record-keeping, currently up to 8 years. DPDP does not
  require erasure where another law requires retention.
- **The audit log** — which `app/models/audit.py` deliberately gives no foreign
  key to `restaurants`, precisely so it survives the deletion of the row it
  describes. A trail erasable by deleting the thing it describes is not a trail.
- **Orphaned rather than deleted** — notifications, outbox events, processed
  messages and preference signals have their restaurant reference nulled. The
  policy reports these separately rather than counting them as deleted.

The customer policy documents `FORGET ME` as what it actually is: a **hard
delete** of taste edges, the signal log, the embedding and the consent, run on
the message — and explicitly *not* a delete of orders, invoices or addresses.
`app/taste/consent.py` promises "Reply FORGET ME any time to erase it" in a
WhatsApp message, and a promise made in a message needs a page behind it.

### ⚠️ Left for a human

- **The Grievance Officer is named as the role, not a person.** The Consumer
  Protection (E-Commerce) Rules, 2020 require a named officer with contact
  details displayed. `support@nokvo.org` is there; the name is not, because
  inventing one would be worse than leaving it visible.
- **None of this has been reviewed by a lawyer.** It is drafted against what the
  code actually does, which is the part that is usually wrong in a policy — not
  against Indian consumer, e-commerce and data-protection law, which is the part
  that needs counsel.
- **There is no self-serve deletion endpoint.** The customer policy describes an
  email/WhatsApp request with a 30-day timeline, which is what exists. Meta's
  App Review also accepts a data-deletion *instructions* URL —
  `/legal/customer-deletion` is that URL — but a callback endpoint would need
  building.

### The footer carries both sets

⚠️ **`/` lists the diner policies as well as the restaurant ones, though the
page talks to restaurants.** Since §85 the root is the front door for everyone:
a diner who followed a link, and Meta's App Review, both arrive at this footer,
and "we only listed the restaurant ones because the page is for restaurants" is
not an answer either of them accepts. Two labelled columns — *For restaurants*
and *For diners* — three documents each, with `support@nokvo.org` and the
marketplace link on the rule below.

The restaurant agreement sits in the restaurant column as "Terms of service"
even though it lives at `/terms` rather than under `/legal`. The split is real
— signed versus published — but nobody reading a footer should have to know it.

### ⚠️ The Flow was not the only checkout, and it was the only one showing the policies

`app/chat/flow.py` has always carried an `EmbeddedLink` reading "Read the Terms
and Privacy Policy" above a required tick, and it now opens `/legal`. But
`CartFlow.offer()` returns `None` for four reasons — no flow id, an empty cart,
more lines than `MAX_LINES`, a failed send ([§68](#68-the-bot-stopped-using-whatsapp-flows-2026-09-02))
— and every one of them drops to the chat path, where `render.ask_for_address`
asked for an address and an order was then placed **with the terms and the
privacy policy appearing nowhere at all.**

Which document a diner had seen depended on whether a Meta provisioning call had
succeeded weeks earlier.

`render._policy_line()` now appends the same `policy_link()` to all three shapes
of that prompt — plain text with nothing saved, buttons with one address, a list
with several — because WhatsApp has three and one of them missing it is the same
hole, only narrower. Three parametrised tests assert it.

⚠️ **Acceptance by placing the order, and only for the terms.** A chat message
has no checkbox. That is fine for terms of service — the customer terms say in
as many words that submitting the order is the acceptance — and it is **not**
fine for the cross-restaurant taste permission, which DPDP requires to be
specific, unbundled and affirmative. That consent stays on the Flow's own tick
and remains ungranted on the chat path, matching `flow.read_address`, which
fails closed for the identical reason. A test asserts the chat prompt says
nothing that could be read as asking for it.

⚠️ **The line is a sentence, not a paragraph, and it cannot be one.**
`payloads.clip` collapses all whitespace on every body it builds — deliberate,
because a newline inside a list row renders as a broken row — so a `\n\n` there
would arrive as a single space and mislead the next reader into thinking there
is a blank line.

### Verified

`2845 passed, 21 skipped` (was 2823 — 22 new in `tests/api/test_legal.py`).
`tsc --noEmit` clean, `next build` clean with `/legal` static and
`/legal/[slug]` dynamic, `npm run lint` unchanged at its pre-existing baseline.
Every document rendered in the browser against the real router: tables, the
consent fence and the cross-links all read correctly, in both themes.

---

## 87. A cover and five more pictures, and the email nobody sends (2026-09-05)

### The gallery

`restaurants.cover_image_url` was the only photograph a kitchen could have.
`gallery_image_urls` adds up to five more — the front, the counter, the seating,
the people.

⚠️ **A SECOND COLUMN, NOT THE COVER MOVED INTO ELEMENT ZERO OF A LIST.** The
cover is the one picture a kitchen is *identified* by: it is what a market card
renders and what a diner recognises in a rail of twelve, and
`components/dine/market/Cover.tsx` reads that column and nothing else. Folding
it into a gallery makes it reorderable, which makes a restaurant's identity
change because somebody dragged a photo. A test asserts the two never reach into
each other.

⚠️ **And the gallery is not a fallback for the cover.** A kitchen with five
gallery pictures and no cover still gets `Cover.tsx` tier two (its first dish
photo) and then tier three (the typographic cover). A picture chosen to sit
third in a gallery was not chosen to be the thing the kitchen is known by.

A **JSON array rather than a `restaurant_photos` table**, following `tags`: a
bounded, ordered list of scalars with no per-row metadata, read whole or not at
all. A table buys per-photo captions and independent deletion; neither exists.
Bounded in `schemas/admin.py` at `MAX_GALLERY = 5` for the same reason `tags`
is bounded there — five is a product limit, since every one of these is fetched
over a diner's mobile connection and the eleventh photograph of a dining room
persuades nobody.

The validator **drops blanks rather than refusing them** — the console renders
five inputs and a kitchen with two photographs leaves three empty, so a 422
there would be the form fighting the person filling it in — de-duplicates, and
⚠️ **checks the scheme.** Unlike a tag, a value that is not an `http(s)` URL
fails at a diner's browser days later as a broken picture with nothing in any
log. `javascript:` is refused for the reason `components/Markdown.tsx` refuses
it in an href.

⚠️ **COLLECTED, NOT YET RENDERED.** Nothing shows these to a diner — there is no
gallery on the market card or the listing, and `PlaceMenu` was deliberately not
widened to carry them, because it is "what +N more expands into" rather than a
place profile. They are stored so the pictures exist the day a gallery does,
which is the same trade `support_email` made below. The console field says so in
as many words rather than implying a feature that is not there.

### ⚠️ An explicit `null` cannot clear a field on `PATCH /api/admin/restaurants/{id}`

Found while testing the above, pre-existing, and not specific to pictures.
`update_restaurant` filters `if v is not None` **after** `exclude_unset`, so a
sent `null` is dropped rather than applied and **no nullable field on that route
can be cleared.** Clearing the gallery works only because `[]` is not None;
clearing a cover has no route at all today.

`PATCH /api/admin/leads` deliberately went the other way
([§84](#84-a-landing-page-for-restaurants-and-the-form-behind-it-2026-09-04)) —
`exclude_unset` alone, so a rep can erase their own note by sending null. The
two are a real inconsistency rather than a rule, and a test now records it where
somebody will find it. Fixing it is a change to every nullable field on the
route — `self_delivery_fee_paise` NULL means "unconfigured" and 0 means "free",
which is exactly the kind of field that would break — so it is left alone here.

### The support email is not sent to, by anything

Asked directly, so it is recorded here rather than only in two column comments.

**There is no mail vendor on this deployment and no code that sends email.** No
SMTP client, no SendGrid, SES, Mailgun, Postmark or Resend — the string "send an
email" appears nowhere in `backend/app/`. `restaurants.support_email` is a
column, a validated schema field and a value read back into the console, and
nothing else reads it.

Every message the product sends goes over **WhatsApp**, through
`app/messaging/notifier.py` and the `whatsapp_accounts` channel registry:
order status, the tracker, the rider link, sign-in codes (as an authentication
template, since a login is by definition outside the 24-hour window).

So the practical position today:

| Address | What happens |
|---|---|
| `restaurants.support_email` | stored; a diner's complaint reaches the restaurant **through the console and nowhere else** |
| `support@nokvo.org` in the policies | an **inbound** mailbox a human reads. Nothing automated sends from it, and the 48-hour acknowledgement it promises is a person, not a job |

⚠️ **The gap is real and `app/models/restaurant.py` already names it:** a rep who
never opens the console never finds out a ticket exists, and the support-standing
penalty in discovery punishes exactly that. A notification when a ticket is
raised is the missing piece — and until a sender exists it should probably be a
WhatsApp message to the owner rather than an email, because WhatsApp is the
channel this product already knows how to reach a restaurant on.

### Verified

`2859 passed, 21 skipped` (was 2845 — 14 new in
`tests/api/test_restaurant_gallery.py`). Migration `e7b2f4a91c60` compared
column-by-column against the model, single head, server default dropped after
backfill exactly as `6e8ee5b3c174` does. `tsc --noEmit` clean, `next build`
clean, `npm run lint` unchanged at its pre-existing baseline.

---

## 88. Email, on Azure Communication Services (2026-09-05)

> ⚠️ **SUPERSEDED BY [§89](#89-smtp-replaces-acs-2026-09-05).** The ACS
> client was written, tested and never sent a message, because no ACS
> resource was ever provisioned. The `Mailer` seam it introduced is what
> made replacing it a file rather than a refactor, and the reasoning below
> about *how a mail send must behave* — after the commit, never raising,
> short timeout, NullMailer default — all survives unchanged in §89.

[§87](#87-a-cover-and-five-more-pictures-and-the-email-nobody-sends-2026-09-05)
recorded that nothing in the product sent email and that
`restaurants.support_email` was a column nothing read. This closes it: a diner's
complaint now reaches the restaurant's inbox as well as its console.

### Why ACS rather than a mail vendor

The hosting is already Azure (§14) — Postgres, Key Vault and blob storage all in
`rg-nokvo-dine-test`. The credential lands in the same vault, the bill on the
same subscription, the sending domain is verified in the same portal. SendGrid
or Postmark would be a fourth account to hold, a fourth key to rotate, and a
fourth processor to name in the privacy policies.

### ⚠️ httpx and a hand-signed request, not `azure-communication-email`

Every other outbound integration here is an httpx call — Meta Graph, Google,
Gupshup, Pidge, Uber Direct, Shadowfax — and the test suite's discipline depends
on it: the fixtures swap `httpx.AsyncClient`'s transport so the **real client
code** runs against a controlled response, for the reason `tests/api/conftest.py`
gives at length — request construction is the thing most likely to be wrong, and
a mock asserting on recorded kwargs passes through every one of those mistakes.
An SDK would have been the one integration that could not be tested that way,
for one endpoint. It also keeps `requirements.txt` where it is.

The cost is that the HMAC signing is ours. It is twenty lines, and the two ways
it goes wrong are both tested:

* ⚠️ **The access key is base64 and ends in `=` padding**, so the connection
  string is split on the FIRST `=` only. Splitting on every one truncates the
  key and produces a signature that is wrong in a way nothing local can see.
* ⚠️ **The bytes that are hashed are the bytes that are sent.** The payload is
  serialised once and handed to both the hash and to httpx. Hashing a
  re-serialised dict and letting the client serialise its own gives two
  different byte strings whenever separators or key order differ — and the only
  symptom is a 401 from Azure with nothing wrong locally.

The query string is part of the documented string-to-sign, and a test asserts
that dropping it changes the signature, because omitting it is the classic way
to get a 401 that looks like a wrong key.

### ⚠️ It has not been sent against a live ACS resource

**No ACS resource is provisioned on this subscription.** The request shape and
the signing scheme are written from Microsoft's documented contract. The tests
prove the client is self-consistent and correctly shaped; they cannot prove
Azure agrees.

On the first real send, check in this order:

1. **401** → the signature. Log the string-to-sign and compare byte for byte;
   the usual causes are the padding split and the content hash above.
2. **202 but nothing arrives** → the sender domain is not verified, or is
   verified but not connected to the ACS resource. This is the failure that
   looks like success, which is why `ACS_SENDER_ADDRESS` is required
   separately rather than defaulted.
3. **`InvalidSenderAddress`** → the address is not on the connected domain.

`az communication email domain show` answers 2 and 3 faster than reading logs.

### Where it is called from, and what it must not do

One caller: `_open_support_ticket` in `app/api/webhooks.py`, **after**
`await db.commit()`. The line it replaced was a comment saying the restaurant
sees a ticket "in the console and, until a mail sender exists, nowhere else".

⚠️ **The ticket is committed before the email is attempted, and nothing about
the email can fail the webhook.** `notify.ticket_raised` returns False for "no
address on file", "no mail configured" and "Azure refused it" alike —
deliberately, because no caller can tell those apart or act differently on them
— and it catches broadly around `Mailer.send` as a belt for the day an
implementation forgets its own promise not to raise. The timeout is four
seconds because this runs inside a webhook Meta is timing.

⚠️ **`NullMailer` is the default and is not an error.** Every deployment is
unconfigured today and must keep working exactly as it did. A caller is written
once against a `Mailer` and never learns whether mail exists.

### What the email says, and what it does not

⚠️ **The diner's phone number is not in it.** The restaurant already has it — it
came with the order and is in the console — and `support_email` may be a shared
mailbox, a forwarding alias, or a phone left signed in at a counter. Widening
where a diner's number lives buys nothing, and the customer Privacy Policy says
we share what is needed to fulfil the order rather than whatever is convenient.
The complaint text **is** included: without it the mail says only "go and look",
which is the notification a busy kitchen learns to ignore.

⚠️ **It says plainly that replying to it reaches nobody.** There is no inbound
mail. A restaurant answering by hitting reply would believe it had answered a
diner who never hears from them — worse than the silence this email exists to
fix, and it costs them their support standing as well. No `replyTo` is set, so
no client can offer a route that goes nowhere.

### Still open

* **No retry.** A refused send is lost; the ticket is not. Durable delivery
  belongs in the `notifications` table and the `Notifier` loop, which already
  exist for WhatsApp and would need a channel dimension — a bigger change than
  this, and not one to make before a single real message has been sent.
* **`support@nokvo.org` is still inbound-only.** The policies' 48-hour
  acknowledgement is a person, not a job.
* **Nothing else emails.** Invoices, order updates and sign-in codes stay on
  WhatsApp, which is the channel this product knows how to reach people on.

### Verified

`2884 passed, 21 skipped` (was 2859 — 25 new across
`tests/support/test_mailer.py` and `tests/support/test_ticket_notification.py`).
Settings documented in `.env.example` and `.env.production.example` with the
`az` commands to provision the resource.

---

## 89. SMTP replaces ACS (2026-09-05)

[§88](#88-email-on-azure-communication-services-2026-09-05) built an Azure
Communication Services client. It never sent a message, because provisioning an
ACS resource means a new resource, a purchased or verified sending domain, and a
DNS change — and none of that had happened.

SMTP against a mailbox that already exists needs none of it. `smtp.gmail.com:587`
with an app password on `officialnokvo@nokvo.org` works today, which the other
one did not.

⚠️ **The `Mailer` seam is why this was a file and not a refactor.** `NullMailer`,
`build_mailer()`, `app/support/notify.py` and the webhook call site are all
untouched: one `Protocol` with one verb, and the provider behind it changed.
Every rule §88 established about how a send must behave — after the commit,
never raising, short timeout, unconfigured is not an error — survives verbatim.
The ACS client is one `git revert` away if volume outgrows a mailbox.

### ⚠️ `smtplib` is blocking, and this is an async application

A direct call would stall the event loop — every other diner's message included
— for the length of a TLS handshake against Gmail. Every send runs in a worker
thread:

```python
await asyncio.wait_for(asyncio.to_thread(self._send_blocking, message), timeout)
```

⚠️ **And the socket carries the same timeout.** `wait_for` cancels the *await*,
never the thread; without a socket timeout a hung server leaks a worker on every
ticket. A test asserts the loop keeps ticking while a slow send is in flight,
because that is the whole reason the thread is there.

### Two ways SMTP fails that only appear against a real server

* ⚠️ **`ehlo` happens twice, and the second one is not redundant.** The
  capabilities a server advertises *before* STARTTLS are not the ones that apply
  after it, and Gmail refuses AUTH on the pre-upgrade set. A test asserts the
  order `ehlo → starttls → ehlo → login → send_message`.
* ⚠️ **465 means implicit TLS; everything else means STARTTLS.** Both are called
  "TLS" and the wrong one does not fail cleanly — it hangs until the timeout,
  because each side is waiting for the other to speak first. The port decides,
  and a test asserts 465 never calls `starttls`.

`smtplib` has no equivalent of `httpx.MockTransport`, so unlike every other
integration here the client cannot be run against a controlled wire. The tests
substitute the `smtplib.SMTP` class and record the **call order**, which is the
part that actually breaks.

### ⚠️ Gmail rewrites a From it does not recognise

`SMTP_FROM_EMAIL` must be the authenticated mailbox or one of its verified
aliases. Anything else does not bounce — it **arrives, from the wrong sender**,
and nothing local says so. Blank falls back to `SMTP_USERNAME`, the only value
guaranteed correct. `build_mailer()` requires host, username, password and a
from-address together, because a half-configured sender fails once per ticket at
send time in a log nobody is watching, rather than once at start-up.

Headers are collapsed to one line before they are set. ⚠️ **A newline in a
subject is header injection.** Nothing reaching this today is diner-supplied —
the subject is built from an order code — but a mailer is a generic thing and
the next caller will not think about it.

### ⚠️ Three things about this account that are worth deciding on purpose

1. **The sender is the sole ultraadmin.** `officialnokvo@nokvo.org` is the
   account [§71.9](#71-plans-kyc-the-agreement-ultraadmin-and-mfa-2026-09-02)
   describes as the SOLE ultraadmin holding no MFA credential, with a grace
   window closing **2026-09-17**. An app password on the identity that owns the
   platform is a blast radius; enrolling that account in 2-Step Verification —
   which is required to mint app passwords at all — may also change what happens
   to the existing one. A dedicated `no-reply@nokvo.org` mailbox would separate
   "can send mail" from "can do anything".
2. **`SMTP_FROM_NAME` is `Nokvo One`.** That is the other product. Mail sent by
   NOKVO Dine about a NOKVO Dine order will arrive from "Nokvo One", which is
   the config as supplied and is a one-line change to `NOKVO Dine` if it was not
   intended.
3. **Gmail's sending limits apply.** Roughly 500 messages a day on a consumer
   account, 2,000 on Workspace, and volume from a new sender attracts
   rate-limiting before it attracts a block. One email per support ticket is far
   inside that today; a per-order receipt would not be.

### Where the credential lives

`backend/.env`, which is gitignored — **not** the repository-root `.env`, which
feeds the legacy stdlib webhook (`start.sh`, `webhook.py`) and sends no mail.
⚠️ `Settings.model_config` sets `env_file=".env"` **relative to the process
working directory**, so the two files are read by two different applications and
a value in the wrong one is silently absent. The tracked templates carry the
keys and no values, which `tests/security/test_repo_hygiene.py` enforces.

Production reads `/opt/nokvo/.env` through `docker-compose.prod.yml`; the app
password belongs in Key Vault beside `database-url`.

### ⚠️ An app password is displayed with spaces and is not one

Google shows an app password as four groups of four — `abcd efgh ijkl mnop` —
and the credential is the **sixteen characters**. Pasting what is on the screen
produces a 535 that reads exactly like a wrong password, and the next hour goes
on regenerating one that was never wrong.

`build_mailer()` strips all whitespace from `SMTP_PASSWORD`. **All of it, not
just the ends** — the spaces are internal, which is the whole problem, and
`.strip()` would leave them. A password with meaningful internal spaces would be
mangled by that; no SMTP provider issues one, and the failure it prevents is the
one that actually happens.

### `python -m app.mailcheck <recipient>`

⚠️ **THE ONLY REAL TEST OF SMTP IS SENDING SOMETHING.** The suite substitutes
`smtplib.SMTP` and asserts the call order, which catches the mistakes that are
ours — the missing second `ehlo`, the wrong TLS mode for a port, a newline in a
header. It cannot catch the ones that are the account's: a revoked app password,
a mailbox that no longer exists, a sending limit already spent, an egress rule
on the host. Those answer only to a real connection, from the host that will be
making it.

Same reasoning and the same discipline as `app/storage_check.py`: it prints
findings, never a credential, and the recipient is a required argument with no
default — a check that silently mailed somebody would be a worse tool than none.

### ⚠️ Measured: the 4-second production timeout has under a second of headroom

A real message was sent on 2026-09-05 — `python -m app.mailcheck
officialnokvo@nokvo.org`, accepted by `smtp.gmail.com`. Timing the handshake
three times from a laptop on a domestic connection in India:

| | run 1 | run 2 | run 3 |
|---|---|---|---|
| TCP connect | 1.46s | 1.36s | 1.47s |
| `ehlo` | 1.97s | 1.71s | 1.98s |
| `starttls` | 2.26s | 2.04s | 2.27s |
| second `ehlo` | 2.68s | 2.31s | 2.61s |
| `login` **(cumulative)** | **3.04s** | **2.64s** | **3.14s** |

That is **before** the message body is transferred, against
`EMAIL_TIMEOUT_SECONDS = 4.0`. The first attempt at a test send failed on
exactly this — reported as a timeout, from a configuration that was entirely
correct.

⚠️ **This does not mean raise the timeout.** Four seconds is a cap on how long a
DINER waits, not an estimate of how long Gmail takes: the send runs inside the
WhatsApp webhook Meta is timing. Raising it to cover a slow handshake makes a
complaint acknowledgement wait longer for an email the diner never sees.

**The real fix is to stop sending inside the webhook** — enqueue and let a loop
deliver, which `notifications` and `Notifier` already do for WhatsApp and would
need a channel dimension. Until then the behaviour on a slow handshake is the
designed one: the ticket is kept, the email is lost.

⚠️ **Measure it on the host that will send.** These numbers are a laptop's;
production is a DigitalOcean droplet ([§66](#66-observability-and-production-on-digitalocean-2026-09-01))
and may be well inside four seconds. `python -m app.mailcheck` is how to find
out, and it deliberately uses **30 seconds of its own** rather than inheriting
the production cap — a diagnostic that reports "timeout" for working
credentials is a check that lies, and the hour after it goes on regenerating a
password that was never wrong.

### Putting it on production

⚠️ **`/opt/nokvo/.env` IS NOT IN THIS REPOSITORY AND IS NOT DEPLOYED.**
`.github/workflows/deploy.yml` excludes `.env` from the rsync **in both
directions**, deliberately — "both must survive every deploy, and `--delete`
would take them otherwise" — and the runner is self-hosted on the droplet, so
there is no SSH from GitHub and no `DEPLOY_KEY` to steal. Production secrets are
edited **on the droplet**, by hand. Shipping code does not carry them.

`scripts/set-smtp.sh <path-to-env-file>` does the edit, following
`scripts/set-spaces.sh` exactly: the password is read from a prompt with echo
off, never passed as a shell argument (where it would sit in `~/.zsh_history`
and be visible in `ps` to every process on the machine), asked twice, stripped
of the spaces Google prints, and the block is **rewritten in place rather than
appended** — two `SMTP_PASSWORD` lines leave which one wins depending on how the
file is read, which shows up as "the credentials are wrong" with both values
looking correct.

⚠️ **EVERY ONE OF THESE RUNS ON THE DROPLET, NOT ON A LAPTOP.** `/opt/nokvo/`
does not exist anywhere else, and running the sequence locally fails four times
in a row — the script refuses on a missing file, `cd` refuses, and
`docker compose` then reads the REPOSITORY's compose file and dies interpolating
`GRAFANA_ADMIN_PASSWORD` from an env file that is also only on the droplet.
Nothing is damaged by that, but nothing is achieved either. `set-smtp.sh` now
says so when the target starts with `/opt/nokvo/`.

⚠️ **AND THE ORDER MATTERS, BECAUSE THE SECRET OUTLIVES THE CODE.**
`/opt/nokvo/.env` survives every deploy by design; `scripts/set-smtp.sh` and
`app/mailcheck.py` only reach the droplet when a deploy rsyncs them. So set the
credential first, ship second, and the deploy's own container rebuild picks the
values up — no manual recreate at all.

```bash
# 1. from the laptop: carry the script over (it is not deployed yet)
scp scripts/set-smtp.sh root@206.189.133.47:/tmp/

# 2. on the droplet: write the credential
ssh root@206.189.133.47
chmod +x /tmp/set-smtp.sh && /tmp/set-smtp.sh /opt/nokvo/.env

# 3. from the laptop: ship the code. The deploy rebuilds the api container,
#    which is what makes `env_file` take effect.
git push

# 4. on the droplet: prove it
cd /opt/nokvo/app
docker compose -f docker-compose.prod.yml exec api python -m app.mailcheck you@nokvo.org
```

If the credential is set AFTER a deploy instead, the running container still
holds its old environment — `env_file` is applied when a container is CREATED,
not when it starts — and it needs
`docker compose -f docker-compose.prod.yml up -d --no-deps api` to pick it up.

⚠️ **STEP 4 IS THE ONLY THING THAT PROVES ANY OF IT**, and it has to run there
rather than on a laptop — see the timing table above. The droplet is in `blr1`;
the numbers that decide whether `EMAIL_TIMEOUT_SECONDS = 4.0` is survivable are
that host's, not a laptop's.

⚠️ **SSH may not be available to you either.** The firewall admits port 22 from
`103.105.103.61/32` alone, and this repository's own deploy uses a **self-hosted
runner on the droplet** precisely so that no SSH is needed to ship. If
`ssh root@206.189.133.47` answers `Permission denied (publickey)`, the
DigitalOcean web console (Droplet → Access → Launch Droplet Console) is a root
shell that needs no key, and steps 2 and 4 can be typed there.

### Verified

`2887 passed, 21 skipped` (was 2884 — the ACS suite replaced by 19 SMTP tests),
plus one real message accepted by Gmail from a development machine.

⚠️ **Production is NOT configured.** `/opt/nokvo/.env` carries no `SMTP_*` keys,
so `build_mailer()` returns a `NullMailer` there and a support ticket stays
console-only — the state §87 describes. The droplet firewall admits SSH from one
address (`103.105.103.61/32`) and this session could not authenticate to it, so
the change is an operator's to make with the script above.
`build_mailer()` confirmed to resolve a real `SmtpMailer` from `backend/.env`
with the right host, port, STARTTLS mode, sender and timeout.

⚠️ **No message has actually been sent.** The credentials are wired and the
client is exercised against a substituted `smtplib.SMTP`, but nothing has spoken
to Gmail. The first real send is the only thing that proves the app password,
and it should be a deliberate test to a NOKVO mailbox rather than a diner's
first complaint.

---

## 90. Key Vault stops being a filing cabinet (2026-09-05)

Asked whether secrets could come from a vault instead of hand-edited env files.
They already could: **`nokvo-dine-kv-82cdcc` has existed since
[§14](#14-azure) and nothing has ever read it.**
`infra/provision-test.sh` writes `database-url`, `session-secret-key` and
`storage-connection-string` into it with `az keyvault secret set`, and then
prints the `az keyvault secret show` commands for a human to copy values out by
hand. Every "pull this from Key Vault" comment in `app/core/config.py` meant a
person opening a terminal. The vault was documentation.

That is what made `/opt/nokvo/.env` a file edited on a droplet, which is the
thing that just went wrong.

### ⚠️ Deploy time, not boot time, and that is the whole decision

The obvious design — `Settings` fetches from Key Vault at start-up — was
rejected. **The app runs on a DigitalOcean droplet in `blr1` and the vault is
Azure `centralindia`.** Fetching at container start makes every boot depend on a
cross-cloud egress path it does not need today, which means a network problem
between two clouds stops the product taking orders. A `.env` read cannot fail.

Fetching at deploy time trades that away for nothing that matters here:

| | deploy-time (built) | boot-time (rejected) |
|---|---|---|
| Hand-editing on the droplet | gone | gone |
| App starts if the vault is down | **yes** | **no** |
| Rotation takes effect | next deploy | next restart |
| Application code changed | **none** | `config.py` |

A fetch failure fails the **deploy** — a person watching a log — and the running
containers keep serving the values they already have.

⚠️ **THE BOOT-TIME MODEL IS THE RIGHT ONE IF COMPUTE MOVES TO AZURE.** There,
Managed Identity means no credential on the host at all, which is the version of
this idea worth having. On a droplet there is no managed identity, so it needs a
service principal secret in a file — trading N secrets for 1, which is a real
improvement but not the one the model is usually sold on. Doing it while on
DigitalOcean buys the availability coupling without the payoff.

### `scripts/pull-secrets.py`

Runs on the self-hosted runner, which *is* the droplet, between the rsync and
the build.

⚠️ **Stdlib only, and no `az`.** It runs on the HOST rather than in a container,
so `pip install` there would put deploy tooling into whatever Python the box
happens to have, and assuming the Azure CLI is installed is assuming something
about a machine nobody provisions by hand. It is `urllib` against the OAuth2
token endpoint and the Key Vault REST API.

⚠️ **It never prints a secret** — not on success, not in an error, not in
`--dry-run`. Its output is a GitHub Actions log. HTTP error bodies are dropped
rather than echoed, because an AAD error repeats the request and the request
carries the client secret.

### ⚠️ The write is the dangerous part, not the fetch

A wrong token fails loudly. Rewriting `/opt/nokvo/.env` — the file holding every
credential the product runs on — fails silently, so that is what the tests are
about:

* **Unmapped keys are left alone.** `infra/secrets.map` starts with four entries
  and that file holds dozens of values. A run that dropped what it did not fetch
  would take production down on the first deploy, and would force the vault to
  be populated perfectly before anything could ship. This is what makes the
  migration incremental: **a secret moves into the vault one line at a time.**
* **A mapped key is replaced, never appended.** Two `DATABASE_URL=` lines leave
  which one wins depending on how the file is read — "the credentials are wrong"
  with both values looking correct. The rule `set-spaces.sh` and `set-smtp.sh`
  are both written to.
* **A commented `# DATABASE_URL=…` is a note, not a setting**, and survives.
* **Every secret is fetched before anything is written**, then written through a
  temporary and renamed. A partial write is a production env file with half its
  secrets, and it happens exactly when the network is already misbehaving.
* **Values go in verbatim** — a connection string carries `=`, `;`, `/` and `+`,
  and anything clever would corrupt precisely the secrets that matter most.
* The file is left `600`, even if it was not.

### ⚠️ The step is skipped until the service principal exists

`if: ${{ secrets.AZURE_CLIENT_ID != '' }}`. Without that guard, merging this
would break every deploy from the moment it landed until somebody finished a
task in the Azure portal. Setup is in `infra/README-secrets.md`.

⚠️ **`Key Vault Secrets User`, not `Secrets Officer`.** The deploy only reads.
An Officer can also write and delete, and a credential living on a build runner
should not be able to empty the vault. The vault's only existing assignment is
`Secrets Officer` to a *human*, which a deploy cannot use.

### What moved, and what has not

`infra/secrets.map` ships with the four secrets actually in the vault today —
`database-url`, `session-secret-key`, `storage-connection-string`, and
`event-hubs-send-connection-string`.

⚠️ **The vault holds a listen AND a send connection string; the application only
publishes.** The map takes the send one. Wiring the listen policy would fail at
the first order with an authorisation error that says nothing about which of the
two it used.

Everything else — Meta tokens, Google, couriers, `SMTP_PASSWORD` — is still in
`/opt/nokvo/.env` and untouched. Moving each is `az keyvault secret set` plus one
line in the map.

⚠️ **`/opt/nokvo/app/.env`, the compose interpolation file, is NOT handled.** It
is a second file with a different job — `DOMAIN`, `GRAFANA_ADMIN_PASSWORD`,
`NEXT_PUBLIC_IMAGE_HOST` — read by `docker compose` itself rather than passed to
a container, which is why running the prod compose file on a laptop fails
interpolating `GRAFANA_ADMIN_PASSWORD`. Collapsing the two is worth doing and is
not this change.

### Verified

`2898 passed, 21 skipped` (was 2887 — 11 new in
`tests/deployment/test_pull_secrets.py`). The workflow parses and the step is
ordered after `Ship the code` and before `Migrate, restart, verify`. The merge
was exercised against a fixture env file: unmapped keys, comments and file mode
all survive; no duplicate lines; no temporary left behind.

### Provisioned and verified against the live vault

| | |
|---|---|
| Service principal | `nokvo-dine-deploy`, appId `d4b62cdb-922d-4943-a9ac-2c6d7d6da589` |
| Role | `Key Vault Secrets User` on `nokvo-dine-kv-82cdcc` |
| GitHub `production` | `AZURE_TENANT_ID`, `AZURE_CLIENT_ID`, `AZURE_CLIENT_SECRET` + variable `AZURE_KEY_VAULT` |

`pull-secrets.py --dry-run` read all four mapped secrets from the real vault —
token acquired, values fetched, nothing written. **The deploy step is no longer
skipped**, so the next merge to `main` writes `/opt/nokvo/.env` from Key Vault.

⚠️ **Read-only was verified from the role definition, not assumed.**
`Key Vault Secrets User` grants `secrets/getSecret` and `secrets/readMetadata`;
`Secrets Officer` — deliberately not granted — grants `secrets/*`, which
includes delete and purge.

⚠️ **No copy of the client secret was kept.** It exists only in GitHub's
production environment, cannot be read back from there, and is regenerated with
`az ad app credential reset --id d4b62cdb-922d-4943-a9ac-2c6d7d6da589` rather
than recovered.

### ⚠️ Still hand-managed: everything the vault does not hold yet

The mail credentials are the ones that matter — production still sends nothing,
because `SMTP_*` lives only in `backend/.env` on a laptop. `infra/README-secrets.md`
has the seven `az keyvault secret set` commands and the map lines that finish it.

⚠️ **Vault entries first, map lines second.** `pull-secrets.py` refuses the whole
deploy when a mapped name is missing — which is the right behaviour and the
wrong order to discover it in.

⚠️ **Only `smtp-password` is a secret; the other six are configuration**, and
they go in the vault anyway. The vault is now the DELIVERY mechanism rather than
just the safe: it is what puts a value on the droplet without anyone opening an
SSH session, which was the entire problem. Splitting them across two places
would put half the mail config back where it started.

## 91. Dev and prod stop sharing a filename (2026-09-05)

The environment split had been a convention, not a mechanism. One branch,
`main`. One filename, `.env`. Which `.env` you were looking at depended on which
machine you were on — `backend/.env` on a laptop, `/opt/nokvo/.env` on the
droplet, plus a third at `/opt/nokvo/app/.env` for Compose's interpolation — and
nothing in a filename told you which. That is the same shape as the failure in
§69: a value whose meaning depends on context nobody can see from the value.

Now:

```
dev branch    backend/.env.dev       ENVIRONMENT=development, laptop only
main branch   /opt/nokvo/.env.prod   ENVIRONMENT=production, droplet only
```

⚠️ **§§66–90 ABOVE STILL SAY `/opt/nokvo/.env`, AND THEY ARE LEFT THAT WAY.**
This file is a dated log of what was decided when; editing sixty sections to
match today would make the record a lie about what those decisions were. But
some of them carry commands — §89's `set-smtp.sh /opt/nokvo/.env` is the one
to watch — and running those verbatim now edits a file nothing reads, which
looks like it worked. **From this section on, the path is `.env.prod`.**

⚠️ **THE NAME IS THE CONTROL, WHICH IS THE WHOLE IDEA.** `.env` is the name that
gets copied between machines — it is precisely how `.env.bak` came to be
committed on 2026-08-18 carrying a live WhatsApp token, while its own first line
said it was gitignored. A file called `.env.dev` holding a production
`DATABASE_URL` looks wrong at a glance. A file called `.env` does not, and never
did. The guard in `app/core/deployment.py` still catches it either way; this
catches it a step earlier, at the point where a human is reading rather than a
process is booting.

⚠️ **`ENV_FILE`, NOT `ENVIRONMENT`, SELECTS THE FILE.** They are different
questions — which file to read, and which deployment this is — and conflating
them would mean setting `ENVIRONMENT=production` on a laptop silently started
reading a file that laptop should never have. `config.py` defaults to `.env.dev`
and production never consults a dotenv at all: the containers get their values
from the real environment, put there by `env_file:` reading `/opt/nokvo/.env.prod`.

⚠️ **THREE DROPLET ENV FILES BECAME ONE, AND `--env-file` IS THE PRICE.** Compose
auto-loads a file named exactly `.env` from the project directory and nothing
else, which is the only reason `/opt/nokvo/app/.env` existed as a separate file
holding `DOMAIN`, `NEXT_PUBLIC_IMAGE_HOST` and `GRAFANA_ADMIN_PASSWORD`. Renaming
the secrets file forces `--env-file` onto every `docker compose` call anyway — so
it now points at `.env.prod` and the second file is deleted. The trap this
introduces is worth naming: a **missed** `--env-file` is not a syntax error. Only
`GRAFANA_ADMIN_PASSWORD` is written `${...:?}`; `DOMAIN` and
`NEXT_PUBLIC_IMAGE_HOST` interpolate to the empty string, so Caddy would request
a certificate for nothing and the deploy would go green. `scripts/deploy.sh` uses
a single `$COMPOSE` variable and `tests/deployment/test_env_split.py` fails on any
bare `docker compose` line in either file.

⚠️ **THE RENAME COULD HAVE TAKEN PRODUCTION DOWN, AND ALMOST SILENTLY.**
`pull-secrets.py` `merge()` reads a missing target as "no existing lines". The
vault map has four entries; `/opt/nokvo/.env` has dozens of values. Pointing the
script at the new path before moving the file would have written a well-formed
four-line env file and started the product with no `DOMAIN`, no WhatsApp
credentials and no SMTP — a deploy that goes green on an outage caused by a
filename. `pull-secrets.py` now refuses a target that does not exist unless
`--create` is passed.

⚠️ **AND THE MOVE ITSELF IS DONE BY THE DEPLOY, BECAUSE THE FIRST VERSION OF
THIS SECTION HANDED IT TO A HUMAN AND THAT WENT WRONG IMMEDIATELY.** The
instructions were four commands starting `cd /opt/nokvo`. They were run on a
laptop. `cd` failed, the rest of the sequence carried on in the checkout — zsh
does not stop on a failed `cd` in a pasted block — and `mv .env .env.prod`
renamed a local file holding a live WhatsApp token. Nothing was lost, only
because `app/.env` happened not to exist locally so the `cat` short-circuited.
(The trailing `# duplicate keys` comment also became three arguments to `uniq`:
interactive zsh has `interactivecomments` off by default.)

The fix is not a better-worded instruction. The self-hosted runner **is** the
droplet — already root, already authorised to restart the product, incapable of
being in the wrong directory. So `deploy.yml` does the move: idempotent, backs
the original up to `.env.pre-split.<stamp>` first, and refuses on a duplicate
key rather than picking a winner. **A step that only works from one directory on
one machine should not be given to a person who is on a different machine.**
That is the same argument §90 makes about the vault, applied to the thing §90
itself left behind.

⚠️ **THE MERGE IS ATOMIC, AND THE FIRST DRAFT WAS NOT.** It appended `app/.env`
onto `.env` and *then* checked for duplicates — so a duplicate left `.env`
half-merged, and the next deploy appended the same file again and failed
identically. Not a failed migration: one that could never succeed, corrupting
the file a little more on every attempt. It now builds a temporary and commits
with one `mv`, the same rule `merge()` in `pull-secrets.py` already followed.
Caught by running it against a simulated droplet, not by reading it.

⚠️ **CI RUNS ON BOTH BRANCHES; ONLY `main` DEPLOYS.** The same suite, deliberately
— the useful question on `dev` is "would this be safe to merge", which is answered
by running what `main` runs, not less. `deploy.yml` filters `branches: [main]` and
re-checks `head_branch == 'main'` in the job's `if:`, because the two failure
directions are not symmetrical: too narrow is a deploy that does not happen and
somebody notices within the hour, too wide is `dev` reaching production and nobody
noticing at all.

### The leak this turned up

Reading `.env.production.example` to rename it found
`SECRET_KEY=ffd42af49a…` — a real `openssl rand -hex 32` value, committed in
`ad8f0b7`, in the file whose own `.gitignore` note says the negation exempting it
"is only safe while the file holds NO values". It signs sessions, rider links,
tracking links and order-history links.

`tests/security/test_repo_hygiene.py` existed to prevent exactly this and was
allowing it: `SECRET_KEY` was on a single global `SAFE` list so that the
development template could carry `dev-only-not-a-real-key-0000000000000000`. One
allowlist for two files with opposite threat models. It is now per-template, and
the production template's is empty — every name that carries a value there is a
live credential. **A blanket allowlist is a hole shaped like whatever is on it.**

Still outstanding, and not fixed by blanking the line: the value is in history at
`ad8f0b7`, and `WHATSAPP_VERIFY_TOKEN` is in history in `.env.bak` at `a0e28d5`
and still matches the live one. Rotating `SECRET_KEY` invalidates every
outstanding rider and tracking link, so it is a decision, not a chore.

## 92. The signup popup was locked to a dead tunnel (2026-09-08)

Clicking **Start WhatsApp signup** on `https://dine.nokvo.org` failed before
Meta's popup existed:

> The domain you are hosting the Facebook Javascript SDK is not in your app's
> Javascript SDK host domain list. Please specify your host domain in the App
> Dashboard login settings.

Nothing in this repo was wrong. `devtools_app advanced_settings` on app
`1380264684311808` reported:

    oauth_redirect_uris:  ["https://shindig-vigorous-aside.ngrok-free.dev/"]
    js_sdk_host_domains:  ["https://shindig-vigorous-aside.ngrok-free.dev/"]

⚠️ **THIS IS §81's DEAD TUNNEL, ON TWO MORE FIELDS.** §81 found
`shindig-vigorous-aside` still registered as the *webhook callback URL* and
concluded it was "almost certainly set for an Embedded Signup test … and never
set back". That was right, and it undercounted. One test put the same hostname
in **three** Meta-side settings, and §81 only looked at the one it was chasing.
`backend/.env:84` carries it a fourth time as `PUBLIC_BASE_URL` — local-only and
harmless, but the same string.

⚠️ **AND `grep -r shindig-vigorous-aside .` DOES NOT FIND THAT FOURTH ONE.**
BSD `grep -r` on macOS does not descend into dotfiles, so every `.env` in this
repo is invisible to the obvious search — the one that reports "3 hits, all in
README" and reads like an all-clear. Name the files:

    grep -rn shindig-vigorous-aside . --exclude-dir=.git ; grep -n shindig */.env .env

Checked while here: §81's own field is **already clean**. `devtools_webhook_list
list_subscriptions` now reports the `whatsapp_business_account` callback at
`https://dine.nokvo.org/…`, enabled, with all five fields subscribed. That one
was repointed after §81; these two were missed because nobody knew to look.

The lesson is not "remember to change it back". It is that **a tunnel URL entered
anywhere in the Meta dashboard displaces a value nobody wrote down**, and the
displacement is silent until a customer is watching. `components/admin/
EmbeddedSignup.tsx` had the rule in a comment the whole time — "the popup returns
a code only to a page whose domain is in the app's Allowed Domains and Valid
OAuth Redirect URIs … That is an App Dashboard setting, not something this
component can compensate for." The comment was correct and the dashboard drifted
out from under it.

### Fixed in the dashboard, because there is no other route

⚠️ **The MCP surface is read-only for app settings.** `devtools_app` exposes
`basic_settings`, `advanced_settings`, `security`, `restrictions` and
`data_protection_officer` — all reads, no write. And `devtools_app security`
reports `allow_api_access_to_settings: false`, so a hand-rolled Graph API write
would be refused as well. **Facebook Login for Business → Settings** in the App
Dashboard is the only place these two lists can change. Note the path: the
product is registered as *Facebook Login for Business*, so `/fb-login/settings/`
and `/fb-login-business/settings/` both bounce to the dashboard; the real URL is
`/apps/<id>/business-login/settings/`.

Both lists now read exactly `https://dine.nokvo.org/`, verified by re-reading
`advanced_settings` rather than by trusting the dashboard's own "Changes saved".

⚠️ **The two fields do not save the same way**, which is worth knowing before
editing them. *Allowed Domains for the JavaScript SDK* commits on Enter and
autosaves immediately. *Valid OAuth Redirect URIs* is a combobox: Enter does
nothing, the typed text just sits there looking committed, and the value is only
taken when the dropdown suggestion beneath it is clicked — after which it still
needs **Save Changes** at the foot of the page. A read-back is the only way to
tell the two apart, because both look identical on screen.

The ngrok entries were **removed**, not left alongside. These are allow-lists; an
ngrok free hostname is reclaimable by a stranger, and leaving it in authorises
whoever holds it next to receive an OAuth code for this app.

Everything else on that page was already right and was left alone: Client OAuth
login `Yes`, Web OAuth login `Yes`, Login with the JavaScript SDK `Yes`, Enforce
HTTPS `Yes`, Strict Mode `Yes`, Login from devices `No`, Embedded browser OAuth
`No`. Strict Mode is why the trailing slash matters — it demands an exact match.

### Verified against the real popup

Production has no restaurants, so the console's signup step is unreachable
without walking the wizard and creating one — and Meta's code is single-use, so
that is not a test you run twice. Instead the SDK was driven directly on the
production origin: load `sdk.js` on `dine.nokvo.org`, attach `FB.login` with the
real `config_id` to a button, and click it for a genuine user gesture. Meta
opened `dialog/oauth?…&domain=dine.nokvo.org` and rendered the real first screen
("Continue as …") rather than the domain error. Closed there — nothing is created
until the code comes back.

### ⚠️ The console could not have told you, and still cannot

The obvious follow-up — "make the component say *why* it failed instead of
'you can start again'" — **is not implementable**, and it is worth writing down
so nobody spends an afternoon discovering that twice.

`FB.login`'s callback was measured in both states against the live app:

    domain refused (from example.com)  ->  {"authResponse":null,"status":"unknown"}
    owner cancelled (from dine.nokvo.org) -> {"authResponse":null,"status":"unknown"}

**Byte-for-byte identical.** There is no error field, and `status` does not
move. Meta renders the reason — a page headed *"JSSDK unknown host domain"* —
**inside the popup**, which is `facebook.com`, cross-origin to the opener. The
page that launched it cannot read a word of it. So the SDK never told the
console anything, the console was not swallowing it, and no amount of inspecting
the response will change that.

What *was* wrong is that the copy asserted the cheerful half of an ambiguity:
"The signup didn't finish. Nothing was saved — you can start again." Both
branches are silent, so a rep facing a dead allow-list would have retried all
day against a setting no retry can fix. The copy now names both possibilities
and says that a second failure means a settings problem rather than a flaky
popup. `lib/fb.ts` carries the measurement next to `onResult` so the next person
does not add a `reason` parameter that can only ever be null.

⚠️ **The reproduction is the useful part**: load `sdk.js` on any origin, attach
`FB.login` to a real button, click it, and read the popup. From a non-allow-listed
origin it renders the exact error a customer sees. That is a five-line check that
does not require breaking the live setting to test it.

## 93. Both public pages were invisible (2026-09-08)

`/` and `/dine` are the only two surfaces that face the open web. Measured
against production before this section, neither was findable:

| | `/` | `/dine` |
|---|---|---|
| Indexable words | 701 | **64** |
| canonical · OG · Twitter | none | none |
| JSON-LD | none | none |
| `<h1>` | 1 | **2**, one a logo |
| `rel=preload` tags | **363** | 5 |
| HTML | **150 KB** | 14 KB |

`robots.txt` **404**. `sitemap.xml` **404**. No `metadataBase`, so Next was
dropping OG images rather than emitting them — which is why every `/dine` link
the bot has ever sent over WhatsApp rendered as a grey rectangle.

### ⚠️ `/dine`'s 64 words were the permission prompt, all of them

The page was `"use client"` and rendered `LocationGate` until the diner decided.
A crawler grants no geolocation, so it never reached the rails: not one kitchen
name, cuisine, locality or price was in the HTML. The marketplace was, to a
search engine, a page that asks for your location and offers nothing.

**The gate stays a wall — that was the explicit call.** So the fix is not to
render the market on the server; it is that `app/dine/page.tsx` is a SERVER
component again, wrapping the client island (`components/dine/market/
MarketShell.tsx`) and adding page copy **below** the gate: what the product is,
how ordering works, and eight questions. 64 → **550 words**.

⚠️ **AND THAT DISTINCTION IS THE WHOLE OF WHY IT IS ALLOWED.** Everyone gets
the same bytes — scroll past the gate and the text is there. Serving a crawler
prose a person cannot reach is cloaking, and it is penalised. The copy sits in
the DOM for both or for neither.

⚠️ **The ceiling is therefore deliberate and should not be mistaken for a
finished job.** These pages can now win brand and category terms. `/dine`
cannot win *"biryani in Banjara Hills"*, because no dish or kitchen name is in
its HTML for anything to match. That needs the market server-rendered, or
per-kitchen pages at `/dine/<slug>` — which is where the long-tail traffic
actually is.

### ⚠️ 363 font preloads, and `subsets: ["latin"]` was not stopping them

`/` shipped **363** `<link rel="preload" as="font">` tags. The cause is that
`Zen_Old_Mincho` and `Zen_Kaku_Gothic_New` are Japanese families, and Google
serves those as hundreds of NUMBERED unicode-range slices — `[0]`, `[1]`, … —
not as the named subsets the `subsets` option filters on. The filter matches
nothing, and next/font preloads every slice. The layout's own comment claimed
the subset option had this covered; it covers what is DOWNLOADED, not what is
PRELOADED, and that gap cost the page its LCP.

`preload: false` on both families: **363 → 4** tags, 150 KB → 81 KB of HTML.
The fonts still load on use, and `display: "swap"` still governs the gap.

### One array per FAQ, rendered and marked up from the same source

`FAQPage` schema describing text a visitor cannot see is one of the few SEO
mistakes that draws a **manual action** rather than a quiet ranking loss. So
each page defines its questions once and maps that array twice — into the
visible `<dl>` and into `faqPage()`. Structurally incapable of drifting.

Proved rather than assumed: a script parses the JSON-LD out of the built HTML,
strips tags to visible text, and asserts every question AND every answer
appears. **32/32 strings present.** Worth re-running whenever the copy moves.

Every number in those answers is checked against code, not against the pitch —
₹7,500/month and "monthly on the 1st, nothing upfront" from
`backend/app/models/plan.py`, the twenty-minute window and courier list from
the page's own `NIGHT` beats, the languages from `backend/app/chat/api.py`.
An answer engine quotes these verbatim to somebody deciding whether to call us.

### ⚠️ robots.txt groups do not inherit

`app/robots.ts` names GPTBot, OAI-SearchBot, ClaudeBot, PerplexityBot,
Google-Extended and the rest as explicitly allowed. **Each named group repeats
the full `Disallow` list**, because robots.txt is not additive: a crawler obeys
the single most specific matching group and ignores every other one, `*`
included. A bare `User-agent: GPTBot / Allow: /` would not have inherited the
wildcard's rules — it would have REVOKED them for that bot.

Which matters here because the disallowed prefixes are `/r/`, `/t/`, `/h/` and
`/a/` — README §70's token pages, whose URLs **are** bearer credentials. Only
`/h/` carried `robots: {index:false}`; the other three had nothing at all, so
until this file existed a shared tracking link was one crawl away from a search
index.

---

## 94. The message-type tracker, and the webhook nobody was listening to (2026-09-08)

`/ultra` gains a fifth tab, **Messages**: every WhatsApp message NOKVO sends,
split into Meta's four billing categories — **service**, **marketing**,
**utility**, **authentication** — across every restaurant, for the last 7, 30 or
90 days.

Until now nothing in the system knew how much WhatsApp was costing, or which
kind of message was costing it. Orders, deliveries, model spend and wallet
balances all had a page; the channel the entire product runs on had none.

### ⚠️ The category is Meta's verdict, not our intention

The obvious implementation is to classify at send time. `payloads.py` knows
perfectly well that `authentication_template` is authentication and that a
free-form `text()` is a service message, and a counter incremented in
`gate.RecordingChannel` would have been half a day's work.

It would also have been wrong in the way that costs money quietly. The category
that gets **billed** turns on facts the send path does not hold:

* which category the template was **APPROVED** under, which is not always the
  one it was submitted under;
* whether the 24-hour customer service window was actually open when the
  message landed — the send path knows when it *queued*;
* whether the message qualified for a free entry point.

A locally-derived tally would agree with the invoice right up until the month it
mattered, and it would disagree silently.

So the source is `pricing.category` on the **delivery-status webhook**, which is
the same discipline the 2026-08-27 currency incident forced on
`record_status` ([§13](#13-decision-log)): a 200
from Graph means "queued", and the provider is the only party that knows
anything more. `app/models/message_usage.py` holds the table,
`app/messaging/usage.py` the write, `handle_statuses` the call.

### ⚠️ The Gupshup route was never running `handle_statuses` at all

Found while wiring this up, and it is the more serious half of the change.

This module's opening claim is that "Gupshup's v3 subscription delivers Meta's
native envelope, so past the authentication check there is nothing
provider-specific left to do" — which is why `iter_statuses` needs no second
implementation. But only `POST /meta` ever added the task. `POST /gupshup/{token}`
added `handle_inbound` and stopped.

`ChannelProvider` **defaults to `gupshup`**. So on the provider every real
restaurant is on, nothing read a delivery status: a sign-in code that failed on
a restaurant's own number looked exactly like one that arrived. That is
precisely the 2026-08-27 incident `handle_statuses` was written to end, still
live on the other path, for eleven days.

One line fixes it, and the tracker would have reported zero for every tenant
without it.

### Sent and billable are two numbers, and both are shown

Service conversations became free on 2025-11-01 and free entry points have
always been free, so `billable` is its own column rather than something inferred
from `category`. A tile showing only a count would answer the wrong question for
the category that is usually the largest, and the tab would not be
reconcilable against an invoice — which is the only reason to build it.

### Three things the table refuses to do

**It does not count statuses.** `sent`, `delivered` and `read` all arrive for
one message carrying the same pricing block. `provider_message_id` is UNIQUE, so
the insert failing IS the deduplication — the same mechanism `processed_messages`
uses inbound and `notifications.event_key` uses outbound. Without it every
number on the page is tripled.

**It does not guess.** A status with no `pricing` block is recorded as
`unknown` and surfaced on the page as **unclassified**, never folded into a
category and never dropped. Dropping it makes the tracker under-report
invisibly; guessing makes it confidently wrong. A climbing unclassified count is
how somebody notices a provider has stopped passing pricing through.

**It does not overwrite a category it already has.** Meta does not send
`pricing` on every status, so a later `read` with no pricing block must not
demote a classified message — counts would drain into `unknown` with nothing
looking broken. The fill-in runs one way only: `unknown` learning its real
category later is an improvement.

### NOKVO's own spend gets a row

A message from the platform number resolves to no tenant by definition
(`routing.resolve_tenant`), and sign-in codes are `authentication` — the
priciest category. Those rows are kept with a null `restaurant_id` and shown as
**NOKVO platform number**, because it is the one line nobody else is watching.

`whatsapp_message_usage` is therefore in `_ORPHANS`, not `_CASCADES`: same
argument as `llm_calls`. A restaurant leaving does not un-send the messages Meta
already charged for, and cascading them would let a delete quietly rewrite a
WhatsApp invoice. The row holds a category, a recipient number and a price band
— no message content.

### The day boundary is UTC on purpose

`occurred_at` is **Meta's** timestamp off the status, not our clock: a webhook
retried across midnight would otherwise land the message on the wrong day. And
the daily chart groups on UTC days because that is what Meta bills on — a tally
cut at midnight IST would never line up with the invoice it exists to be checked
against. The console renders each day in the reader's timezone, which is a
label, not a boundary.

### Four categories, four validated hues

`components/charts/tokens.ts` already documents that the categorical palette
stops at four slots — a fifth puts yellow beside orange and fails the all-pairs
separation floor. Four categories is an exact fit, so the tab reuses the
existing palette unchanged, re-validated in both modes (light: worst adjacent
CVD ΔE 9.1; dark: 8.4 — both PASS).

`unknown` is deliberately **not** given a fifth hue. It is drawn in neutral grey
because it is the absence of a category rather than another one.

The light-mode run returns a contrast WARN on two slots, which obligates visible
labels or a table view rather than a legend swatch. The tab ships both: each
category tile carries its swatch, name and number, and the per-restaurant table
below is fully readable with no colour at all.


---

## 95. Nothing could find the site, and the markup was never the reason (2026-09-08)

Searching for "NOKVO Dine" returned nothing pointing at `dine.nokvo.org`.
[§93](#93-both-public-pages-were-invisible-2026-09-08) had just shipped the SEO
infrastructure, so the instinct was that something in it was wrong. Nothing in
it was.

### What the live site was already serving, checked rather than assumed

| Surface | State |
|---|---|
| `https://dine.nokvo.org/robots.txt` | 200, `Allow: /`, correct disallows, correct `Sitemap:` line |
| `https://dine.nokvo.org/sitemap.xml` | 200, both URLs, right host |
| `/` and `/dine` | `<meta name="robots" content="index, follow">`, correct canonical, full OG/Twitter, 2 JSON-LD blocks each |
| `X-Robots-Tag` | absent — nothing blocking at the header either |

There is no `noindex` anywhere and no crawler is refused. §93's work is intact.

### ⚠️ The site had simply never been discovered

Google finds a page two ways: a link from something it already crawls, or a
sitemap submitted through Search Console. `dine.nokvo.org` had **neither**.

* `robots.txt` and `sitemap.xml` went live **the same day** — their own
  docstrings record that both were 404s until then. The public pages themselves
  were four days old.
* No Search Console property existed, so nothing had ever been submitted.
* **`https://nokvo.org/` returns HTTP 404** — the apex brand domain has no
  homepage, and `www.nokvo.org` does not complete a connection at all despite
  DNS pointing at Azure Static Web Apps. So the one site that would naturally
  link to the subdomain is dead, there is no inbound link anywhere, and there is
  no domain authority to inherit. That estate is another product's Azure
  production (§14's `rg-nokvo-prod`) and was **not** touched.

Confirmed empirically: `site:dine.nokvo.org` returns zero pages.

The lesson is worth keeping because the instinct was wrong in a specific way.
Perfect technical SEO on a domain nothing links to and nobody has submitted is
a locked building with excellent signage. **Discovery and markup are separate
problems, and only one of them was solved.**

### Two verification methods, kept on purpose

Search Console accepts several proofs of ownership and is happy to hold more
than one at a time. Both are in place, and the redundancy is the point: a
property that loses verification stops reporting, and re-verifying is a
round-trip through a console rather than a deploy.

| Method | Where it lives | Token |
|---|---|---|
| HTML file | `frontend/public/google8e17d3b5e818aacb.html` | `google8e17d3b5e818aacb` |
| Meta tag | `lib/site.ts` → root layout | `yFjtTc3WuR8EYmuHXyR-BJa-jOQ1ivk-EA757X0X4tY` |

They are DIFFERENT tokens, and that is normal — Search Console issues one per
method. Neither supersedes the other.

⚠️ **THE ` (1)` A BROWSER APPENDS TO A SECOND DOWNLOAD IS FATAL AND SILENT.**
Google fetches the exact path `/google8e17d3b5e818aacb.html`, and the file's own
body names that exact filename. Committing
`google8e17d3b5e818aacb (1).html` serves a 404 at the path Google asks for while
the file sits in the repository looking correct. It is renamed on the way in.

⚠️ **`output: "standalone"` DOES NOT SHIP `public/`.** Next traces dependencies
into `.next/standalone` and leaves `public/` and `.next/static` behind —
verified here: the built `.next/standalone` contains `node_modules`,
`package.json` and `server.js` and nothing else. `frontend/Dockerfile` line 30
copies `public/` in at the runtime stage, which is the only reason this works.
Anything that ever replaces that Dockerfile must keep that line, or verification
breaks with no other symptom.

Proved rather than assumed: the Dockerfile's runtime layout was reconstructed
locally, `node server.js` started against it, and
`GET /google8e17d3b5e818aacb.html` returned **200** with the exact expected body
— while the `(1)` filename returned 404, confirming nothing catches it.

### The verification tag, and why it is not a secret

`GOOGLE_SITE_VERIFICATION` lives in `lib/site.ts` beside `SITE_ORIGIN`, with the
same env-with-a-production-default shape.

⚠️ **It is deliberately public and must stay that way.** Its entire function is
to be served in the `<head>` where Google can fetch it — a token hidden in Key
Vault verifies nothing. It grants no access and proves only that one Google
account owns one domain, which is why it is not treated as a credential.

⚠️ **Declared once, at the root layout.** Next merges metadata field by field
down the segment chain, and neither `app/dine/layout.tsx` nor
`app/(kitchens)/layout.tsx` declares `verification`, so both public pages
inherit the tag. A copy in each would be the same drift `lib/site.ts:ORG`
already exists to prevent.

⚠️ **Both forms Search Console offers are accepted.** It hands out the same
token twice — bare for the meta tag, prefixed `google-site-verification=` for
the DNS TXT record — and which one reaches a clipboard is chance. The prefixed
form pasted into a meta tag verifies nothing and fails **silently**, so the
prefix is stripped in code rather than left as a trap for whoever rotates it.

Guarded rather than passed straight through: `??` catches an unset variable but
not one set to the empty string, and `verification: { google: "" }` renders an
empty tag that reads as a broken claim rather than no claim.

⚠️ **The tag proves nothing until it is deployed.** Google fetches the live
page; a token that exists only in this repository fails verification, and a
failed check has to be retried from the Search Console side.

Proved rather than assumed: a production build was run and the rendered
`.next/server/app/index.html` and `dine.html` both carry
`<meta name="google-site-verification" content="…"/>` with the prefix stripped,
alongside the unchanged `robots` and `canonical` tags.

### What is still outstanding

* **Submit the sitemap and request indexing** in Search Console, once deployed.
  A four-day-old subdomain with no backlinks takes days to weeks to appear even
  after submission; the branded exact-match query is what will work first.
* **Bing Webmaster Tools**, which is also what several answer engines read.
* **`nokvo.org` returning 404** is the largest remaining SEO problem and is not
  this repository's to fix.

## 96. Chat requests were bypassing the WhatsApp Flows (2026-09-09)

The Flows existed, but the chatbot did not consistently dispatch to them:
typed cart edits missed the cart-view shortcut, cart mutations rendered only
buttons, checkout and new-address buttons entered the old chat address prompt,
and `order_status` only produced prose. The notification tracker also filtered
out Gupshup accounts even when they had a configured tracking Flow.

The webhook now sends the cart Flow for explicit cart navigation and successful
cart mutations, preserving clarification and customization responses. Checkout
and new-address requests open the existing order Flow's ADDRESS screen directly.
Its payload contains the current quantities and all declared address fields;
opening it does not place an order. Address collection remains part of checkout,
not a standalone address-book editor, and empty/below-minimum carts still refuse
checkout. Navigation shortcuts precede typed-address capture and match whole
requests so item edits and actual address text still reach their handlers.

Order-status requests and acceptance notifications share the live tracker
builder for both providers. Lookups are scoped to restaurant and diner; multiple
active orders produce a selection list, otherwise the latest order remains
available after completion. A new tracker replaces the prior token, matching
the existing tracking-token policy. A rejected chatbot send restores the old
token and returns the database status. Cart/address send failures retain the
button/text fallback and clear the failed form's pending session state.

Regression coverage lives in `backend/tests/cart/test_flow_dispatch.py`, with
both-provider notification coverage in the existing tracking-Flow suite. No
published Flow definitions or database schema were changed. Live delivery still
requires the tenant's configured, published Flow IDs and a working encrypted
endpoint/keypair for the tracker.


---

## 97. Every flow was a DRAFT, and every instrument said fine (2026-09-09)

Reported as "whatsapp flow isnt working when its supposed to" — the same
sentence as [§68](#68-the-bot-stopped-using-whatsapp-flows-2026-09-02), seven
days later. This time **all three** flows were missing on a live production
number.

### What was ruled out first, and how

| Suspect | Verdict | Evidence |
|---|---|---|
| Not deployed | ✗ | CI and Deploy both green for `6c6b584` at 01:00 IST; `/ready` reports `database ok, loops ok` |
| A regression in §96's dispatch rewrite | ✗ | 37 tests across `test_flow_dispatch.py` and `test_flow_repair.py` pass |
| App Review permission missing | ✗ | Meta MCP: `whatsapp_business_management` is `is_live: true`, `DEVOPS_APPROVED`, **advanced** — as is `whatsapp_business_messaging` |
| Key Vault secrets absent | ✗ | `public-base-url` and `delivery-callback-token` exist; untagged is the normal state — `--sync-new` creates vault entries **from** the droplet's file, which is how 36 of 41 got that way |
| §68's two repair bugs regressing | ✗ | The "no early return" comment and the `polled_at`-before-attempt stamp are both still in `reconciler.py` |

⚠️ **`ChannelProvider` is irrelevant here and looked relevant for a while.**
`repair_flows` calls `self._meta()` unconditionally, so a Gupshup tenant is
repaired against Meta Graph like any other. That is correct — the WABA is the
restaurant's own either way — but it means provider is not a candidate cause,
and half an hour went into confirming that.

### ⚠️ The real finding: §68 closed one silence and left another

§68's whole subject was that `CartFlow.offer()` returned `None` for four
reasons without saying which. It named all four. It did not look one layer
down, at the thing that would actually **fix** a null id:

```python
token = creds.get("access_token") or ""
if not (token and account.waba_id):
    return []          # no log, no counter, every hour, forever
```

A repair that **never starts** and a repair that **starts and is refused by
Meta** are indistinguishable on every dashboard — `nokvo_flows_missing` sits at
the same non-zero value for both — and they need opposite responses. One is a
broken row here; the other is Meta's answer. The failing branch at least logged
through `log.exception`; this one produced nothing at all.

`nokvo_flow_repair_blocked_total{reason}` now counts it, through one
`_repair_blocked` helper so the reasons stay a closed set — the same discipline
`_flow_skipped` applies on the send path. Three reasons, deliberately separate:
`no_access_token`, `no_waba_id`, `credentials_unreadable`.

⚠️ **A NULL credentials column is NOT `credentials_unreadable`, and the test
caught the assumption.** `app/core/crypto.py:decrypt_json` returns an empty
bundle for a null token *on purpose* — "a row that exists before onboarding has
finished legitimately holds no credentials yet, and that is not the same failure
as a key mismatch." So a null column reports `no_access_token`. Calling it
unreadable would send whoever reads the metric hunting a key rotation that never
happened. Both states are now pinned by their own test.

### ⚠️ The answer only ever existed where nobody could reach it

This is the part worth keeping. §68 made the question answerable — from
Prometheus, which `deploy/Caddyfile` **deliberately does not route** (that
omission is its access control), or from container logs on a droplet whose
firewall admits SSH from one address, or from a database whose trusted sources
list three IPs. All three are correct security decisions. Together they meant
the diagnosis required being at one particular laptop, and the loop that would
fix it runs **hourly**, so each guess cost an hour.

`python -m app.onboarding.flows` closes that:

```
cd backend
../scripts/with-db.sh nokvo_prod .venv/bin/python -m app.onboarding.flows status
../scripts/with-db.sh nokvo_prod .venv/bin/python -m app.onboarding.flows repair [restaurant_id]
```

⚠️ **From `backend/`, not the repo root** — the virtualenv is `backend/.venv`
and the package is `backend/app`, and `with-db.sh` ends in `exec "$@"` so it
runs wherever it was called from. From the root it fails on both counts. This
was got wrong once already, in the first version of this section.

`status` prints exactly what the repair decides on — provider, connection
status, whether a WABA id and an access token are present, and the three flow
ids — and flags the tracker's separate endpoint precondition. It reports token
**presence, never the value**: `scripts/with-db.sh` goes to some length to keep
a password out of scrollback and shell history, and printing a Meta grant would
undo that for a credential of the same weight.

`repair` runs the same `OnboardingService.repair_flows` the reconciler runs,
immediately, with `logging.basicConfig` turned up so **Meta's own refusal text
reaches the terminal** rather than being swallowed by `log.exception` into a
file nobody can read. It ignores `polled_at`: the hourly backoff exists so a
WABA that cannot hold flows does not become a rate limit, and one person typing
one command is not that. It exits non-zero while a flow is still missing, so it
is usable in a check rather than only by eye.

### ⚠️ And then the actual cause turned out to be none of the above

Everything above is a real gap and stays. It was not the bug.

`app.onboarding.flows status` against production returned **all three flow ids
set**:

    restaurant 1  (meta_cloud, live)
      waba_id           4399441257052944
      cart_flow_id      1426173412812830
      customize_flow_id 1376573964626580
      tracking_flow_id  1536258854490942

So provisioning had worked, `repair_flows` had nothing to repair, and
`_flow_skipped("cart", "not_provisioned")` could never have fired. Asking Meta
what those ids actually were:

    1426173412812830  NOKVO Dine order      status: DRAFT
    1376573964626580  NOKVO Dine customize  status: DRAFT
    1536258854490942  NOKVO Dine tracking   status: DRAFT

**`MetaOnboardingProvider.publish_flow` existed and had no caller anywhere in
the application.** The only reference to it was a sentence in
`ensure_order_flow`'s own docstring explaining that publishing is separate and
deliberate — which it is, and which is right, and which nothing then did.

A DRAFT flow, in that method's own words, *"reaches only people holding a role
on the app"*. So every flow NOKVO has ever provisioned rendered for whoever
built it and for **no diner at all**.

⚠️ **THIS IS README §2's FIRST TRAP, EXACTLY.** Registering a callback URL and
the WABA actually delivering to it are separate facts, and the second is the one
that silently is not true. Here it is `cart_flow_id is not None` versus
`status == "PUBLISHED"`. §68 built a counter for a null id and an alert for a
null id; a DRAFT id is not null, so every instrument stayed green while nothing
worked. **The presence of an identifier is not evidence that the thing it names
is usable, and this codebase has now learned that twice.**

`app.onboarding.flows status` now reports Meta's live status beside each stored
id and flags `DRAFT` as "never reaches a diner". `flows publish <id>` is the
deliberate step that did not exist — printing what it would do and refusing
without `--yes`, because a published flow cannot be deleted or updated
afterwards and one published from broken JSON is permanent.

### ⚠️ The tool told its first lie within a minute of existing

The first production run reported `access_token UNREADABLE` on a healthy row.
`scripts/with-db.sh` sets `DATABASE_URL` **and nothing else**, so a laptop run
reads the LOCAL `whatsapp_credentials_key` — unset, since there is no
`backend/.env.dev` — against production's ciphertext. The database was
production's; the key was not.

That sent the diagnosis toward a key rotation for several minutes. It now
distinguishes "no key in THIS environment" from "key mismatch", because a
diagnostic that reports a false fault is worse than one that reports nothing:
the first is acted on.

### ⚠️ The tracker was one command from being permanently broken

Before publishing, Meta was asked what it thought of the three flows. All three
returned `validation_errors: []` — and the tracker returned this:

    endpoint_uri: https://shindig-vigorous-aside.ngrok-free.dev/api/webhooks/flows/…

**That is §92's dead tunnel, on a FIFTH field, and it is the one that would have
become unfixable.** §92 traced the same hostname through four places and wrote
the fourth off: *"`backend/.env:84` carries it a fourth time as
`PUBLIC_BASE_URL` — local-only and harmless, but the same string."*

It was not harmless. `PUBLIC_BASE_URL` is precisely what `_tracking_endpoint()`
reads, so a local-only value **escaped into a Meta-side object** at provisioning
time and sat there. Publishing would have frozen a tracker pointing at a host
that answers 404, permanently, on the one flow that has an endpoint at all.

The lesson §92 drew was that a tunnel URL entered in the Meta dashboard
displaces a value nobody wrote down. This extends it: a tunnel URL in a **local
env file** does the same thing, one provisioning call later, and lands somewhere
irreversible. `backend/.env` now holds an empty `PUBLIC_BASE_URL` with the
reasoning inline — unset means `_tracking_endpoint()` returns None and the
tracker is skipped, which is the correct failure.

### What was done

| Flow | Before | After |
|---|---|---|
| `NOKVO Dine order` | DRAFT | **PUBLISHED** |
| `NOKVO Dine customize` | DRAFT | **PUBLISHED** |
| `NOKVO Dine tracking` | DRAFT, pointed at a dead tunnel | DRAFT, repointed to `https://dine.nokvo.org/…` |

The callback token in the flow's URL was checked against Key Vault first and
matched, so only the host was wrong. `dine.nokvo.org/api/webhooks/flows/…`
answers 405 to a GET, which is the route existing and refusing the wrong verb.

The tracker is deliberately still a draft: its endpoint has been corrected but
never exercised end to end, and it is the only one of the three that can be
wrong in a way publishing makes permanent.

### ⚠️ And the endpoint nothing could repair — the same bug, third time

Deployed at 10:31 IST. The reconciler picked restaurant 1 up unprompted and the
key went from `" "` / `MISMATCH` to a real PEM with `signature_status: VALID`,
which is the marker column and the widened query both working. The tracker was
still unopenable.

`ensure_order_flow` passes `endpoint_uri` **only when it creates a flow**, and
`repair_flows` provisions only what is MISSING — a tracker whose id is set is
not missing. So an existing flow's endpoint was frozen at whatever it was born
with, and nothing anywhere could change it. That has now bitten the same flow
twice: first a dead ngrok tunnel (§97), then the shared
`DELIVERY_CALLBACK_TOKEN` path, which stopped resolving the moment endpoints
became per tenant. The key was right and the address was wrong.

`_repair_tracking_endpoint` reads Meta's registered value and repoints when it
differs — and it runs **whether or not anything was missing**, because "nothing
is missing" is precisely the state a stale endpoint lives in. That early return
is now the third time this codebase has had to learn that `if not missing:
return` skips the case the repair exists for; §68 was the first, the key upload
was the second.

### Still outstanding

* **Publish the tracker**, once a real order has proved the endpoint answers.
* **Rotate `DELIVERY_CALLBACK_TOKEN`.** It is the whole authentication for the
  flows and courier webhooks, and it was read out of a flow URL during this
  investigation.
* **Check production's own `PUBLIC_BASE_URL`.** The droplet's value was never
  read here; if it still carries the tunnel, the next provisioning call rebuilds
  this bug.


---

## 98. Every tracker was encrypted to a key no number held (2026-09-09)

[§97](#97-every-flow-was-a-draft-and-every-instrument-said-fine-2026-09-09)
published the cart and customize Flows and left the tracker a DRAFT, on the
grounds that its endpoint had never been exercised. That caution paid.

The tracker could never have worked, for any restaurant, since the day it was
written.

### The fault

Flows with a data-exchange endpoint encrypt their payloads. Meta registers the
business public key **against a phone number**, and encrypts with whatever key
the sending number holds. `app/flow_keys.py` uploaded to
`settings.platform_phone_number_id` — hardcoded, all three references. The
tracker is sent from the *restaurant's* number.

    platform   1342343178954784   a real PEM
    tenant     1272600789272160   business_public_key: " "   MISMATCH

`grep whatsapp_business_encryption` across the tree hit `flow_keys.py`, one
config comment and one docstring. **No code path anywhere posted a key to a
tenant's number.** Every tracker ever provisioned was undecryptable.

### ⚠️ Why a per-tenant key forced a per-tenant endpoint

A Flow data-exchange request is `{encrypted_flow_data, encrypted_aes_key,
initial_vector}` and nothing else. No phone number, no WABA, no flow id —
`flow_token` appears only *after* decryption, which is the thing that cannot
happen until a key has been chosen. And `ping` carries no `flow_token` at all.

So there is no way to attribute a request to a tenant from its body, and every
restaurant pointed at one shared URL built from a single platform-wide
`DELIVERY_CALLBACK_TOKEN`. **The URL is the only place tenant identity can
live.** Meta says the same thing from the other side, for exactly this shape of
business: *"Since Solution Partners manage multiple businesses, use a dedicated
endpoint and an encryption key pair for each WABA."*

Hence `whatsapp_accounts.flow_endpoint_token` — unguessable, minted per
account, resolved on every request. The same discipline as §70's token URLs,
where holding the link is the whole of the authentication.

### ⚠️ The repair could not see the thing that needed repairing

`repair_flows` computes what is missing from **null flow ids**, and returns
early when none are. Every production tenant already holds all three ids. So a
key-upload hooked into provisioning would never have fired for a single
existing restaurant — the same shape as §68's bug, where the repair sat behind
an early return for "nothing is mid-onboarding" and was unreachable in the only
situation it existed for.

The private key lives in `credentials_encrypted`, which no `WHERE` clause can
read. Hence `flow_key_uploaded_at`: a marker column purely so the reconciler
can *select* the accounts that need one. Two facts, two columns — the same
reasoning as `subscribed_at` versus `subscription_verified_at`.

### What the key state actually is

⚠️ **The stored key is not evidence.** `_provision_flow_key` reads
`business_public_key_signature_status` back from Meta before deciding it has
nothing to do, because a re-registered number silently invalidates the key
while the row still holds one. That is `MISMATCH`, and it is what production
was showing.

⚠️ **Coexistence reonboarding is a re-registration.** `reconnected()` now
clears `flow_key_uploaded_at` so the hourly repair re-uploads. Cleared rather
than uploaded inline: that path is a webhook handler with no retry behind it,
while `repair_flows` already survives a Meta failure without losing the tenant.
The tracker is broken until the next tick, which is bounded — the alternative
was permanent.

⚠️ **The private half is stored only after Meta accepts the public half.**
Storing first would leave a key with no counterpart registered anywhere, which
is indistinguishable from a working account until a diner opens the tracker.

⚠️ **A valid key is never reissued.** Meta encrypts with whatever it last
accepted, so replacing a `VALID` key makes every in-flight request
undecryptable — the rotation trap `flow_keys.py`'s docstring described and
nothing enforced. `test_an_account_holding_a_valid_key_is_not_reissued_one`
enforces it now.

### The cost this buys, stated honestly

The private key lives in the Fernet bundle, so **`whatsapp_credentials_key`
rotation now takes the flow endpoint down with it** — an unreadable bundle is
an undecryptable flow. That is the price of not adding a second secret store,
and the column's own docstring invited it ("one opaque column rather than one
per secret").

### The tenancy boundary the change created

A per-tenant endpoint means a `flow_token` minted for one restaurant can be
replayed against another's URL. `app/api/flows.py` resolves the order from the
token and refuses when its `restaurant_id` differs from the account whose
endpoint it arrived on. `test_another_tenants_flow_token_is_refused` pins it,
**with a positive control** — the identical request on the token's own endpoint
must be answered, or the 403 proves nothing.

### ⚠️ Subscribing was half the job

`flows` was added to the `whatsapp_business_account` subscription on
2026-09-09, beside the five fields already there. **Nothing read it.** A
subscribed field with no handler is the same silence with a longer setup, so
`handle_flow_events` was added in the same sitting — `ENDPOINT_ERROR_RATE`,
`CLIENT_ERROR_RATE`, `ENDPOINT_AVAILABILITY` and friends at ERROR, a status
change at INFO, counted as `nokvo_flow_alerts_total{event}`.

⚠️ **THE WHOLE `value` IS LOGGED, NOT ONLY THE FIELDS THE HANDLER NAMES.** Meta
publishes no schema for this payload; the field names came from a third-party
client library — evidence, not proof. `routing.py:ECHO_KEY` records what a
wrong guess costs: `smb_message_echoes` delivers its array under
`message_echoes`, so a handler reading `value[field]` found nothing, said
nothing, and read as "no echoes" rather than "wrong shape". Dumping the payload
makes a wrong guess cost a scruffy log line instead of another silent month,
and `test_an_unrecognised_shape_still_reaches_a_human` pins it.

The task is registered on the Gupshup route too. Whether Gupshup forwards this
field is unknown and untested; the handler finds nothing when it is absent,
which costs nothing and is one less thing to remember at cutover.

### `app/flow_keys.py` is deleted

It could only ever address the platform number. Leaving it would leave two ways
to do this, one of which is wrong. `python -m app.onboarding.flows keys`
replaces it and reads the signature status back per tenant — the check whose
absence let this ship. **Nothing tested `flow_keys.py` at all**, and no test
asserted which number a key was uploaded to. That is the gap, precisely.

### Still outstanding

* **Verify how Meta sends `ping`.** The route decrypts before checking
  `action == "ping"`; Meta's endpoint guide describes an unencrypted health
  check. One is wrong and it has never been exercised.
* **Rehearse the tracker while it is still a DRAFT** — a draft renders for
  anyone holding a role on the app — and only then publish.


---

## 99. The address gate was eating the diner's order (2026-09-09)

Measured first. Three traces put a normal order at **9 diner actions** on the
Flow path, 16 for two dishes where one has options — against a target of 5–6.

⚠️ **The Flow path is the SLOWER one**, by three actions. It buys a quantities
screen and a terms tick and still cannot skip the address confirmation, because
the cart Flow is static and has no endpoint. Worth knowing before optimising
the wrong surface.

But the traces turned up something that is not a UX problem at all.

### ⚠️ "also add two naans" was sent to Google Places as an address

While a diner is being asked where to deliver, every typed message goes to
`AddressNavigation.typed`, whose only test is `looks_like_an_address` — and
that is **length alone**, ten characters. Its own docstring defends the
looseness: *"Anything cleverer — requiring a digit, requiring a comma —
refuses real addresses."* Right for addresses, and it made every mid-checkout
food request an address.

"also add two naans" is eighteen characters. It was geocoded, matched nothing,
and came back as *"I couldn't find that address on the map."* **The naans were
never added and the message was gone.**

`extract.looks_like_cart_operation` now guards the gate, keying on the
**operation verb** `_OPERATION_WORDS` already defines. Deliberately not on a
number word: `_NUMBERS` contains "one" and "a", which appear in real addresses
("One Horizon Center"), and keying on those would send genuine addresses to the
cart pipeline — the same bug pointing the other way. An address has no verb.

The asymmetry decides the trade: **a false positive costs a clarifying
question; a false negative costs the diner their order.**

### ⚠️ FORGET ME did not work mid-checkout

`consent.py` promises *"Reply FORGET ME any time to erase it"*, and the check's
own comment claimed it was *"checked first"*. It was not — it sat **below** the
address gate. So while `stage == await_address`, "forget me" (nine characters,
under `MIN_ADDRESS`) came back as *"that doesn't look like an address"*, and
"forget my data" was sent to Google.

A DPDP promise that holds only when the diner is not mid-order is not a
promise. It is checked above the gate now, which is where the comment always
said it was.

### ⚠️ A failed lookup silently turned "save my address" back ON

`from_text` cleared `pending_flow` on an empty result, and the retry returns
through `typed()`, which called `from_text` with `house=None, landmark=None,
save=True`. So one failed Google lookup threw away the flat number and the
landmark the diner had just typed into the Flow — and flipped **"Save this
address for next time"** back on for somebody who had deliberately unticked it.

`address_retry` now carries all three across the retry. **A convenience may
fail open; a consent may not** — the same rule `flow.py:read_address` already
applies in the other direction, where `save` fails open and `taste` fails
closed.

### ⚠️ "my address" was the phrase that hid the address book

`_ADDRESS_VIEW` mixed two opposite requests. Every phrase in it routed to
`_send_address(new_address=True)`, which sets `saved = []` — so the one thing a
diner says when they want to **reuse** what they gave you last time was exactly
what made them type it again.

Split into `_ADDRESS_SHOW` and `_ADDRESS_NEW`. Both still reach the address
surface; only the second suppresses what is saved.

### A late add returns to the address, not the cart

`Effect.mutated` unconditionally reopened the cart Flow, which overwrites
`stage` and `pending_flow`. A diner who added a naan while being asked for
their address was sent back to the beginning of checkout. It now reopens
ADDRESS with the new total, saved addresses one tap away.

### `pending_flow` is a namespace, not a slot

It held one form at a time and four things wrote it: the cart Flow's token, the
customize Flow's token, the button-picker's answers, and Google's address
candidates. Each stamped over whatever was there, with no check and no log — so
typing an address, getting "which one is yours?", then tapping a dish with
options destroyed the candidate list, and the diner retyped the whole address.
`webhooks.py` already routed the ORDER TRACKER around this slot for exactly
that reason; nothing else was protected.

One key per kind now, and the key IS the kind — the `"kind"` field that
disambiguated is redundant. Every clear is scoped: a cart submission no longer
throws away an address list the diner is still looking at.

⚠️ **`_slots()` reads the pre-namespace shape too.** A diner mid-form when this
deploys holds `{"kind": …}` at the top level; without that their open Flow would
submit into "unrecognised token" and land at the cart summary. Same courtesy
`render.ADDR_RAW` is kept for.

⚠️ **A test caught the one mapping that was wrong.** `_send_address` offers the
CART Flow opened at its ADDRESS screen, so a refused send strands a *cart*
token, not an address one. Dropping the address slot there would have left a
live token for a form the diner never received.

### ⚠️ Saved addresses skipped the verification rule — and the obvious fix was worse

README §75 requires a Google-verified pick to place an order. It was enforced
only where an address is FIRST typed: `addr:use:<id>` and the Flow's `saved_id`
both went straight to `place()`, and `too_far` answers "deliver it" when
coordinates are missing — correctly, since a missing input must not become a
refusal. So every row saved before §75 kept ordering to an unchecked address.

**The first fix refused them, and `test_an_ungeocoded_address_takes_the_flat_fee`
rejected it immediately.** That test says what the plan had missed: an
ungeocoded row is the NORMAL state on a deployment with no Places key — §75's
own "Not done" says production is exactly that. Re-verifying there sends every
saved address into `suggest()`, gets `[]` back, and answers "I couldn't find
that address on the map" forever. A missing dependency would have become a
restaurant that cannot take orders.

So it re-verifies **only when Places is configured**, and places without a
radius check when it is not. Both halves are pinned.

### The photo, and two things paid for and thrown away

**The duplicate photo** was `if not selection` — inferring "no customization
step" from an empty selection. `{}` is exactly what `default_selection(groups)`
returns when no option carries `is_default`, and what `read_response(...)`
returns when every group is optional and nothing was ticked. Both diners HAD
seen the card, whose `header_image` is the photo. `card_shown` is now told
rather than inferred.

**`_send_address` computed a throwaway `_checkout()` on every checkout** — and
`_checkout` is not a read: it loads the address book, sets `ADDRESS_STAGE` and
commits. On the path that actually sends the Flow the result was discarded and
`CartFlow.offer` overwrote the stage a moment later. Two commits and a wasted
prompt, per checkout. Computed lazily now.

**Every greeting cost two model calls, one of them binned.** `_rich_reply`
renders `greeting` and `menu_lookup` as lists and `continue`s, dropping
`outcome.reply` — after the composer had already run, on top of the router's
~1.9s. `MessageIn.rich_surface` lets the caller say it will render, so the
spend is skipped. The diner API sets nothing and still gets its sentence.

### Still outstanding

* **105 inbound messages were `ignored` in 24 hours** while `bot_enabled` was
  off, with nothing telling the diner and nothing alerting anyone. That is how
  a switch stayed off for 70 minutes during service.
* The action counts are unchanged — 9 / 16 / 7 against a target of 5–6. This
  pass bought correctness, not brevity; §B onwards is where the number moves.


---

## 100. Reviewing the ordering work, and two rules it broke (2026-09-09)

The efficient-ordering, batch, checkout, menu-picker, voice and durable-inbox
modules were written in parallel with §99's bug fixes and reviewed before
merging. The work is sound: everything is flag-gated **off** by default and
pilot-scoped, `deepgram_language` is typed `Literal["multi", "te"]` (which is
the real Nova-3 constraint, not a guess), the batch extractor emits words only
and leaves ids to `resolver.py`, and `menu_picker` is a NEW Flow with its own
`menu_flow_id` rather than an edit to a published one.

`app/chat/voice.py` is careful where it matters: the media id is regex-bounded,
the download host is allow-listed to `.fbsbx.com`/`.fbcdn.net`, redirects are
refused on both fetches, size is capped while streaming rather than trusting
`content-length`, and an over-long transcript is REFUSED rather than truncated
— closing the silent 4,000-character cut §99 recorded.

Two things were wrong, and both were rules this repository had already written
down.

### ⚠️ `.replace(tzinfo=UTC)` on a value from Postgres, for the fourth time

`InboxWorker.drain_once` compared `row.available_at.replace(tzinfo=UTC)` against
`now`. asyncpg returns AWARE datetimes and `.replace` **relabels** rather than
converts, so the comparison is only correct while the session timezone happens
to be UTC.

`app/core/db.py:as_utc` exists for precisely this and says so: *"`market.py` hit
it… `mfa.in_grace` hit it… `TermsAcceptance.live` hit it. Three fixes in three
places is how a fourth gets written, so it is one function now."* This was the
fourth. It uses `as_utc` now.

### ⚠️ Fast checkout refused every order on a deployment with no Places key

`checkout.review` returned `address_not_verified()` for any address without
coordinates. With a Google key that is right — README §75 requires a verified
pick. **Without one, no address is ever geocoded**, so every fast checkout would
have answered "I couldn't find that address on the map" and the restaurant could
take no orders at all.

`Places.configured` states the rule being broken, in its own docstring: *"An
unconfigured deployment must behave EXACTLY like one where Google found nothing
— the verbatim address, no coordinates, no radius check — rather than like one
that is broken. That is what makes this feature safe to ship before the key
exists."* And §75's own "Not done" records that production still has no key.

Now conditional on `AddressResolver.configured`, matching the guard §99 put on
`AddressNavigation.use_saved` an hour earlier — the same trap, found twice on
two paths in one day, both times caught by
`test_an_ungeocoded_address_takes_the_flat_fee` or its reasoning.

**The pattern worth keeping: every ordering path that consults a geocode needs
to answer "and if there is no key?", and the answer is always "place it".**

### The action-count test, and one failure that would not reproduce

`test_saved_address_journey_with_late_add_takes_five_actions` asserts the whole
five-action journey including the replay guard — the test that makes the target
falsifiable rather than aspirational.

It failed once, in the first full run after these files appeared on disk, and
then passed in five consecutive full runs and in every subset. There is no
order-randomising plugin, and the confirmation TTL is three minutes, so neither
explains it. The most likely cause is pytest importing a file mid-write while
the modules were still being saved. **Recorded as unreproduced rather than
fixed** — if it returns, it is order-dependent global state and the suspects are
`routing`/`registry` caches, which `tests/cart` does not clear the way
`tests/channels` does.


### ⚠️ Postscript: the endpoint repair could not see the account either

Verified against Meta after `7c45dc1` deployed: the tracker was **still**
pointing at the shared callback token, hours after §98's repair shipped.

`_repair_tracking_endpoint` was correct. The query that decides which accounts
reach `repair_flows` was not — it selected only accounts with a null column, and
the moment the key upload populated the last one, the single production tenant
stopped matching and was never looked at again.

**That is the third time in this codebase, and the second time in one day.**
§68's repair sat behind "nothing is mid-onboarding". The key repair sat behind
"no flow id is null". This one sat behind "some column is null" — and the fix
for the previous instance created it.

The distinction that was missing: **a null column is state WE own and can be
repaired once; a registered `endpoint_uri` is state META owns and drifts on its
own** — when `PUBLIC_BASE_URL` changes, when somebody edits the dashboard, when
a flow is re-provisioned. External state cannot be reconciled by a one-shot
check, so the selection is now every ACTIVE account due by `polled_at`. The cost
is one Graph GET per live tenant per hour.

It was found by asking Meta what the endpoint actually was, not by reading the
code — which is the same lesson §98 drew about stored ids, arriving again from
the other side.


---

## 101. Part B was already built; the number was not proved (2026-09-09)

Every item in §2 of the ordering plan turned out to be implemented by the merged
work — `more:last` reopens the category the diner was in, `menu_picker` takes
several dishes and quantities in one submission, `addition_summary` returns one
updated cart with **Add items / Edit cart / Place order**, and
`webhooks.py:975-993` intercepts a dish tap with option groups and opens the
options form **directly**, skipping the "Customize?" card entirely.

⚠️ **That last one leaves `MenuNavigation._item`'s `offer_customization` branch
unreachable from a tap.** It is kept as the fallback it now is, but two places
decide the same thing and only one of them runs.

### What was missing was the measurement

The plan's own verification says the action count must be **asserted, not
described** — "an action count nobody counts is an aspiration". The
returning-diner journey had a test. The one the baseline put at **sixteen** —
two dishes, one needing options — had none.

    test_two_dishes_one_with_required_options_takes_five_actions

**Sixteen to five.** What collapses it: both dishes and their quantities arrive
in one picker submission; the dish needing options opens its form directly; and
checkout reuses the saved address without asking.

⚠️ **An "action" here is one INBOUND message** — a tap, a typed message, or a
Flow submission. Opening a Flow CTA sends nothing inbound, so it is not counted.
The 9/16 baseline figures DID count it, so the two are not directly comparable;
the honest claim is that the same journey now costs five inbound messages.

### Two things the test taught about testing this

⚠️ **`handle_inbound` commits on its own session.** Reading `DinerSession` back
through the test's `db` returns the identity-map copy from before the handler
ran, so an assertion about what the handler just wrote passes or fails on stale
data. `_fresh_session` re-reads with `populate_existing`. `expire_all()` is the
wrong tool — it triggers lazy IO outside the greenlet and raises
`MissingGreenlet`.

⚠️ **A first-time diner cannot be tested in the cart suite.** Typing an address
into the cart Flow records taste consent, which needs the `diners` table that
`tests/cart/conftest.py` deliberately does not create. The journey worth
asserting is the returning diner anyway — a first-timer necessarily pays for
entering an address once.


---

## 102. Part C was built too; what it spent was invisible (2026-09-09)

Multi-item extraction is implemented and wired into the typed path —
`pipeline.py:124-133` routes `multi_item_order` and `simple_cart_add` through
`app/cart/batch.py`, which returns bounded proposals and leaves menu ids to
`resolver.py` exactly as the split requires. "Two Chicken 65, one without
onions, three naans… actually two" is handled.

What was missing is the half the plan named as a condition, not a nicety.

### ⚠️ The second model call reached no counter at all

`app/cart/extract.py` records a **measured** decision not to put a model in the
extraction path: *"the router already costs p50 ~1.9s on the WhatsApp path, a
second model call would roughly double that."* Batch extraction reverses that
decision. The plan accepted the trade and said the pilot **must measure latency,
not assume it**.

`batch.extract` did `text, _ = await Dispatcher().complete(...)` — discarding the
`attempts` that carry the model, the latency and the token counts. And
`accounting.record` had exactly **one** caller in the whole application: the
console SSE endpoint. So no WhatsApp-path model spend has ever reached
`llm_calls`, and the newest, largest source of calls was the least visible.

That is not only a dashboard problem. `app/core/limits.py:within_daily_budget`
sums `llm_calls` tokens, and its docstring is blunt: *"A RATE LIMIT DOES NOT
BOUND A BILL… 600 model calls an hour, sustained, is a perfectly ordinary
looking traffic graph attached to an invoice nobody authorised."* **A source of
calls the cap cannot see is a source of calls it cannot cap** — and this one
fires on every ordering message.

Recorded now, attributed to the tenant that spent it.

⚠️ **Guarded at the call site as well as inside `record`.** The console's caller
runs it AFTER the reply is complete, so `record`'s own try/except is enough
there. This one sits mid-extraction, before the diner has anything — so a
counter that cannot be written must not be able to take the order with it. It is
recorded BEFORE parsing, so a call that was paid for is counted even when the
model returned something unusable.

The first version of the test asserted the unsafe behaviour — that a metrics
failure kills the order — which is how a gap becomes a specification. It asserts
the opposite now.

### The comment that lied for months, corrected

`cart/intents.py` said *"The pipeline expands this into one add per dish"* for
`multi_item_order`. Nothing did: `pipeline.py` called `propose()` once, so a
multi-item message resolved to nothing and came back as "I couldn't tell which
item you meant". The expansion is real now, but it lives in `batch.py` and only
when `ordering_batch_enabled` is on for that tenant — with the flag off, the
mapping still yields a single add. The comment says so.


---

## 103. Checkout gets an endpoint, because §44's premise expired (2026-09-09)

§44 refused a data-exchange endpoint for the cart in as many words:

> STATIC, NOT DATA-EXCHANGE, AND THAT IS THE WHOLE ARCHITECTURE … an address
> cannot be checked against a map while the diner is looking at it. Both of
> those want an endpoint, and **both are worth less than the entire encryption
> stack they would cost**.

That was correct arithmetic against the price at the time. **The price has since
been paid for a different reason.** The order tracker needed an endpoint, so
[§98](#98-every-tracker-was-encrypted-to-a-key-no-number-held-2026-09-09) built
per-tenant keys, per-tenant endpoints, provisioning, repair and
rotation-on-reconnect — verified working today, a `421` from a real key on a
real number. The stack is no longer a cost this feature has to justify.

What it buys is the round trip §44 accepted: today a first-time diner types
their address INTO the form, the form closes, Google's "which one is yours?"
arrives as a separate chat message, and they tap. Three turns for one answer.

### ⚠️ The cost the plan did not name

An endpoint makes checkout depend on **our** uptime. The static flow renders
even when this application is down; a data-exchange flow does not.

That is not hypothetical, and §98 is the proof: the tracker was undecryptable
for months and nobody noticed, because a tracker is secondary. Checkout is not.

So the published static flow **stays**, `cart_flow_id` keeps pointing at it, and
this is `cart_flow_v2_id`. The ladder is v2 → static flow → button cart, which
is the same three-level fallback discipline `CartFlow.offer` already uses.

### The token had to become resolvable

A decrypted callback carries `{action, screen, data, flow_token}` and **nothing
else** — no diner, no restaurant. The tracker gets away with it because its
`flow_token` IS an order's tracking token, resolvable by the hash lookup the
tracking page already uses. Checkout has no such natural key.

`diner_sessions.flow_v2_token` is a column rather than a key inside
`pending_flow`, because the lookup is BY TOKEN ACROSS DINERS and no portable
`WHERE` reaches inside a JSON blob — the same reason
`whatsapp_accounts.flow_endpoint_token` is a column. The lookup is scoped by
restaurant as well as token, so one tenant's endpoint cannot answer for a
session another tenant minted.

`app/api/flows.py` also had to learn to route: it dispatched every callback to
`tracking_flow.exchange`, which was right while the tracker was "THE ONE FLOW IN
THIS PRODUCT WITH A `data_api_version`".

### What the tests are standing in for

Flow JSON can only be validated by uploading it, and a published flow can never
be updated. So `tests/cart/test_order_flow_v2.py` is a substitute for that
upload: every `${data.x}` resolves on its own screen, every `${form.x}` names a
component that exists, `routing_model` covers every navigation, no empty
strings, no `data-source` bound to an empty array behind a visible component,
`terms` required and `save` not — and **no `If`, no comparison condition**,
which is the construct §44 refused and this file must keep refusing.

### Wired, and still inert

`cart_flow_v2_id` is provisioned beside the other three — created as a DRAFT,
never published here, its `validation_errors` read back before the id is stored.
It has its own entry in the repair's `missing` list, so a tenant that already
has everything else still gets it; that is the mistake §98's postscript records,
not repeated.

`_send_address` now tries **v2 → the published static flow → the button cart**.
Each rung works without the one above it, which is the whole point: the static
flow renders when this application does not.

The terminal submission routes on `flow_v2_token` before anything else, because
that column is the only identifier a callback carries.

⚠️ **`ORDERING_FLOW_V2_ENABLED` defaults off, and nothing publishes the flow.**
Until somebody runs `flows publish` deliberately, the flow is a DRAFT — which
renders for anyone holding a role on the app and for no diner at all. That is
the rehearsal, and it is the only one available before a decision that cannot be
reversed.

### What the callback is allowed to trust

⚠️ **A pick we never offered is refused.** The chosen `place_id` arrives from
the diner's client, so an id we did not send is a claim rather than a choice —
and adopting it would spend a Google Details call on somebody else's place. The
chat list is safe by accident, because it indexes into the candidates it stored;
this path has to check, and does.

⚠️ **`terms` absent is refused,** not assumed. It is `required` in the JSON, so
a submission without it is a client that did not honour the contract, and a
consent fails closed.

⚠️ **The token is cleared before anything is placed** — the same rule
`CartFlow.submitted` follows, and what stops a redelivered submission ordering
twice.

With no Places key the typed address is used as written, matching
`Places.configured`'s rule for the third time today.

### Still not done

Nobody has opened this flow on a real handset. It is provisioned as a DRAFT and
sent only when the flag is on, so nothing reaches a diner yet — and it must not
be published until it has been opened, submitted and seen to place an order.


### A repair you can ask for, rather than wait an hour for

`REPAIR_INTERVAL` is deliberately an hour — §68 set it there because a WABA that
genuinely cannot hold flows would otherwise be retried against Meta every twenty
seconds, turning a repair into a rate limit. That reasoning still holds for the
loop. It is the wrong wait when somebody is standing there having just deployed
a new flow.

`.github/workflows/repair.yml` brings it forward. It runs the same idempotent
`repair_flows` the reconciler runs, on the droplet's own runner, so it needs no
database firewall change and no SSH.

⚠️ **A SEPARATE WORKFLOW FROM `diagnose.yml`, NOT A TASK IN IT.** That file
states that every task in it is read-only and that "anything that FIXES
something belongs in its own workflow with its own approval". Adding a mutating
task there would have made its own contract untrue — and the contract is what
makes it safe to hand to anyone who can dispatch a workflow.

⚠️ **IT DOES NOT PUBLISH AND MUST NOT LEARN TO.** Publishing is irreversible, so
it stays in the CLI behind an explicit `--yes`, typed by a person who has read
what they are about to make permanent.

⚠️ **The exit code is kept**, unlike the diagnostic's. A diagnostic exits
non-zero when it FINDS something, which is its normal case. A repair exits
non-zero when something is STILL missing after it ran, which is a failure worth
seeing red.


---

## 104. Address reuse: one place, one row, and a word that did nothing (2026-09-09)

Most of part E arrived with the merged work — saved addresses are offered
immediately, "same address" resolves to the most recent, and §99 stopped "my
address" hiding the address book and stopped a failed lookup discarding the flat
number. Two things were left.

### ⚠️ "Home" could never have worked

`AddressNavigation.typed` matches a typed word against
`normalise(a.raw)`, `normalise(a.line)` and `normalise(a.label)`. **Nothing in
this application writes `label`.** It is null on every row, so that third arm is
dead — and "Home" is exactly the word a diner reaches for. The test passed
because its fixture sets the label by hand, which is how a dead branch looks
alive.

The plan predicted this in as many words: *"`label` is never written today, so
nothing is called 'Home' — that column needs populating first or the feature has
nothing to match on."*

Rather than invent a labelling UI, "home" now resolves against the address book
— **only when the book holds exactly one address**, where it cannot mean
anything else. With two, it stays unresolved on purpose: a diner with a home and
an office who types "home" and is sent the office has been given a wrong answer
confidently, which is worse than being asked.

⚠️ `normalise` survives a null label (`str(raw or "")`), so the dead arm was
never a crash. Worth checking before reporting one.

### ⚠️ Two spellings of one place were two rows

Dedup compared `raw` alone, over the five most recent rows. So "Sai Residency Rd
5" and "sai residency, road no 5" became two entries — two identical-looking
choices in the picker, and a diner picking the older one gets the flat number
they later corrected.

`google_place_id` is Google's own answer to "is this the same place", which is
precisely the question being asked. It is now the first test.

⚠️ **`raw` stays as the second test**, because it is the only one that works
before a place is geocoded — which is every row on a deployment with no Places
key. That is the same rule `Places.configured` has now forced in four separate
places today: **an ungeocoded address is normal, not broken.**


---

## 105. The last thing read before money moves did not name the money (2026-09-10)

Most of part F arrived with `app/chat/checkout.py`: one expiring confirmation
over a verified snapshot, fingerprinted so a cart or address that changes
underneath forces a fresh one. What the plan flagged separately was still true.

`render.confirm_higher_delivery` is what a diner sees when the courier quotes
more than the cart showed. Its own docstring is proud of naming both figures and
the difference — *"₹39 as shown, ₹94 to your address — ₹55 more"* — and it is
right that this beats "delivery is now ₹94".

⚠️ **But the button underneath it says "Place order".** This is the last thing
read before money moves, and it named a delivery delta rather than the amount
being agreed to. The recomputed total appeared for the first time AFTER the
order existed, in the confirmation message. **A final confirmation that does not
state the amount being confirmed is not one.**

It now says "That makes it ₹442.50 in total."

⚠️ **RECOMPUTED, NOT ARITHMETIC AT THE RENDER LAYER.** `calculate_totals` is
"the only place these numbers are produced", and a total assembled anywhere else
is a second definition of the bill — which is the §5 invariant this codebase
checks on the order row rather than trusting. The caller hands the quote in as
`delivery_paise_override` and shows what comes back.

`total_paise` is optional so a caller that genuinely cannot recompute gets the
old sentence rather than a wrong number. Every caller in this application can.

The test that matters is not that a total appears but that it is **the same
total that gets charged**: it reads the figure out of the message, taps through,
and compares it to `orders.total_paise` in paise — because "442.50" and "442.5"
are the same money and a string comparison fails on the zero.

## 106. An order nobody came back to, and the evidence we already had (2026-09-10)

A diner says "2 chicken biryanis", is asked where to deliver, and puts the phone
down. Nothing noticed. `DinerSession.stage` stayed `await_address` forever, so
the next message — two days later, saying "hi" — was geocoded:

```
diner (Tuesday 21:04)   2 chicken biryanis
bot                     Where should I deliver?
diner (Thursday 13:20)  hi
bot                     I couldn't find "hi" — what's the full address?
```

Same shape as the four bugs in §100's part A: **state that outlives the intent
it was recorded for.** The fix is an expiry on the state machine we have, not a
new one. After `ORDERING_IDLE_RESET_MINUTES` (default 15) of diner silence the
next message abandons the cart, clears the conversation memory, and starts over
— with a line naming the food that was dropped, because a cart that empties
itself between two messages is indistinguishable from a bug and the diner is the
one person who cannot check.

**Lazy, not swept.** The reset happens on the diner's next message, not on a
timer at minute sixteen. `bot_paused_until` already set the house style: "an
expired value reads as 'not paused' with no sweeper needed". Nobody can observe
a cart between two of their own messages, so the behaviour is identical, and a
sweeper would be a task to supervise, a second writer racing the webhook for the
same rows, and a source of unprompted messages to people who did not ask for one.

`CartStatus.abandoned` already existed and nothing wrote it. This is what it was
for; the cart is closed, not deleted, so what somebody nearly bought survives.

### ⚠️ The bug in the first version, and why "no evidence" was the wrong default

Shipped, deployed, and it did not fire. The reset reads
`last_diner_message_at`, a new column, and every existing row had a null. Null
was read as **"no evidence — not idle"**, chosen so a deploy could not
mass-abandon every live cart at once. That reasoning was sound and the
conclusion was still wrong, because it made the feature unfireable in the one
case that matters most:

**the stamp is written under the bot gate, and the bot had been off for twelve
hours.** Every message in that window returned above the stamp, so a diner who
was ignored all night came back with a null and was treated as if they had just
spoken. The first message after the outage only started the clock.

`processed_messages` knew the whole time. The gate **claims what it drops** —
it has to, so WhatsApp stops redelivering and the 24-hour service window stays
honest — so `MAX(received_at)` for that diner is the true last time they spoke,
bot on or off. The null path now asks it: one indexed query, once per diner,
ever. Unknown is still not idle; there is just far less that is unknown.

The rule this leaves behind: **when a default exists to make a migration safe,
check whether the safe default is also unreachable.** A guard that can never
open is not conservative, it is off.

`diagnose bot` now prints, per diner, the last-spoken time, whether it came from
the stamp or the ledger, and how much grace is left — because the decision was
made on a timestamp nothing displayed, and that is what cost the round trip.

## 107. The order view: two buttons, a tappable menu, one flow (2026-09-10)

The order showed three buttons — *Place order*, *Edit cart*, *Add items* — and
two of them opened WhatsApp Flows:

| Control | What it did | Cost |
|---|---|---|
| Place order | address + confirm flow | correct |
| Edit cart | `_send_cart` → the **cart flow** | a form to look at your own cart |
| Add items | `more:last` → the **paged quantity flow** | a tap, a round trip, a form, a submit |

"Add items" was the worst of it. It bought nothing: the tap did not add
anything, it only asked for a menu. One naan cost four interactions.

**Now:** the summary carries `[Place order] [Edit cart]`, and the dishes follow
as a second message — an interactive list, ranked by `most_ordered`. Tapping a
row adds that dish. `item:<slug>` already routed to a direct add for a dish with
no option groups, so the rows needed no new action, only somewhere to live.

⚠️ **TWO MESSAGES, NOT ONE, AND THAT IS A CONSTRAINT NOT A PREFERENCE.** A
WhatsApp interactive message carries up to three reply buttons **or** one list,
never both. Folding the dishes into the summary would have made it a list
message, and *Place order* — the one control that has to be effortless — would
have become the second tap of a list instead of a button. The extra bubble buys
that button back.

### Place order is the only control that opens a flow

Extended to *Edit cart* and typed "show my cart", which both used to open the
cart flow. Being handed a form is a fair price for checkout, where an address
and a confirmation are genuinely needed; it is not a fair price for glancing at
a cart or changing a quantity. Those now answer with `cart_line_list` and
ordinary buttons, which is also what lets the add-items list travel with them.

**Still reachable:** "See menu" on a dish's customization card
(`render.offer_customization`) opens the paged quantity flow, since `more:` is
unchanged and `batch.enabled` is on. That is a dish card rather than an order
view, and picking several quantities at once is what that flow is good at — but
it is the one surviving path to a flow that *Place order* did not open.

### What did not change

The measured journeys. `test_efficient_ordering.py` still pins **five actions**
for both the saved-address journey and the two-dishes-with-required-options
journey. The helpers there were reading `sent[-1]`, which is now the list rather
than the controls; they search for the buttons message instead. A test that
counts actions must not break when presentation moves — if it does, it was
counting messages.

Every cart display now goes through `CartNavigation.summary()`. Four call sites
used to build the pair by hand, and only one would have grown the list — so a
diner's options would have depended on how they arrived at their own cart.

## 108. Clearing a cart: attack the confirmation, not the tap (2026-09-10)

There was no way to empty a cart by tapping anything. Typing worked, and cost
two turns and two model calls:

```
diner  clear my cart          → classify → CartOperation.remove + looks_like_clear
bot    Clear your whole cart? Reply yes to confirm.
diner  yes                    → classify again
bot    Cleared 3 item(s).
```

`pipeline.py:_clear` states its reason exactly, and it is the interesting part:

> The one operation with no cheap undo. Always ask, even when the reference is
> perfectly unambiguous.

**That is a claim about the undo, not about clearing.** So build the undo and
the question stops earning its place. The arithmetic settles it: a confirmation
charges a turn to EVERY diner who meant it, to save a turn for the few who did
not. An undo charges only the ones who were wrong — and it is the same one tap.

Clearing is now one action, reversible in one:

```
Cleared — 3 items removed.        [Undo]
```

### The undo is a status flip, which is why it is honest

`clear` does not delete lines. It calls `abandon_cart`, which sets
`CartStatus.abandoned` — so quantities, snapshotted prices, variants and chosen
options are all still sitting there, and `restore_cart` puts them back with one
field. An undo built on re-adding from a snapshot would re-price at today's menu
and have to reconstruct `variant_key`; this one cannot drift because nothing
moved. `uq_active_cart_per_diner` is partial, so a closed cart stops blocking
the next one — the same property `mark_ordered` relies on.

Two guards, both load-bearing:

- **Ownership is rechecked, never inferred.** The cart id arrives from a button
  that has been sitting in a diner's chat history. It is an argument, not a
  capability, so restoring verifies restaurant AND diner.
- **It refuses once a new order has real lines.** Two active carts cannot exist,
  and silently merging a fresh order into a resurrected one is worse than saying
  the old one is gone.

### Reaching it

A **"Clear everything"** row at the foot of the Edit-cart list, shown only when
the cart holds more than one line — a single-item cart already has *Remove*, and
a second way to do one thing is just a way to pick the wrong one. Typed phrases
(`_CART_CLEAR`) take the same path with no model call.

⚠️ **No cancellation phrasing in that set.** `app/cart/intents.py` has the rule:
cancelling an ORDER and emptying a CART are different acts, and conflating them
"would let 'cancel my order' silently discard a cart while the real order
stood". Every phrase names the cart, the basket, or starting over.

The pipeline's confirming path stays for phrasings the whole-phrase set misses.
A missed phrasing costs a turn; a false positive costs somebody's dinner.

## 109. The cart receipt was one run-on line, for everyone (2026-09-10)

Found while adding the clear button, and it had been shipping to every diner:

```
*Your order* • 2 × Chicken Biryani — ₹838 • 1 × Butter Naan — ₹60 Subtotal ₹898 Tax ₹44.90 *Total ₹982.90*
```

`payloads.clip` collapses whitespace, and it is right to: a newline inside a
LIST ROW renders as a broken row rather than a wrapped one, which is what its
docstring says. But it was also applied to message **bodies**, where WhatsApp
renders newlines perfectly well — so every `render.py` function that carefully
assembled a receipt out of `\n` had that work undone on the way to the wire.

`clip_body` keeps the line breaks and still enforces Meta's limit. Rows,
headers, footers and button titles keep `clip`.

The rule worth keeping: **a helper named for its truncation was doing something
else as well.** The collapse was never mentioned at the call sites, so six of
them inherited a decision made for a seventh.

## 110. One form for the whole order, and the ladder that ranks it (2026-09-10)

Two complaints, one cause. "It's not using the flows" and "place order should
send customization + cart + address" are the same problem seen from both ends.

### Why the flows disappeared

Not the button work — `ordering_fast_checkout`. `checkout.start` short-circuits
for the commonest diner there is, one saved geocoded address, and returns a
BUTTON confirmation before any flow is considered. That was §F's success
condition: skip the form. Removing the cart and picker flows left that journey
with no flow in it at all, and the short-circuit became visible.

### The ladder, which is the real answer

```
v3  (options + quantities + address + confirm, one form)   ← new
v2  (address + confirm, endpoint-backed)
fast checkout (one-tap button confirmation)                ← §F
static flow (published, no endpoint, survives our downtime)
button cart
```

⚠️ **THE CONSOLIDATED FLOWS OUTRANK FAST CHECKOUT; THE STATIC ONE DOES NOT.**
Both orderings are wrong on their own. Fast checkout first means "place order"
opens nothing. Fast checkout last means a returning diner is handed the static
flow, which cannot show a saved address and so asks them to type one they have
already given us — trading §F's measured five actions for a form with *more*
questions. A flow that can carry the address wins; otherwise the fastest
confirmation wins. `test_efficient_ordering` still pins five actions, unchanged.

### v3 introduces no construct that has not already shipped

`If` conditions and dynamic `min/max-selected-items` were refused twice, and
stay refused — a published flow can never be edited, so a construct that turns
out not to render is permanent. "Options if applicable" is a conditional, and
it is resolved WITHOUT one:

- the **entry screen is chosen at send time** — a cart whose dishes ask nothing
  opens on CART;
- the **endpoint names the next screen** in its reply, which is what
  `data_api_version` is for.

Everything else is borrowed intact: the option pools are `customize.py`'s
(`MAX_GROUPS` radios and `MAX_GROUPS` checkboxes, `visible` bound to plain
booleans, because a component is one kind or the other), the quantity dropdowns
are `flow.py`'s, and ADDRESS and CONFIRM are v2's, delegated rather than copied.
`test_order_flow_v3` walks the serialised JSON and fails on any of the three
forbidden strings.

**The one new idea** is that the option pool is filled ACROSS dishes rather than
for one: a checkout form cannot open once per dish, so group *i* is labelled
"Chicken Biryani — Spice". A cart whose questions overflow six slots skips the
screen entirely and keeps the answers it has — never a silent subset.

⚠️ **`payloads.flow` DROPS THE DATA WHEN `live` IS SET**, and it is right to:
a `data_exchange` open is answered by the endpoint, so baking a copy in the
send renders stale and then flickers. The entry screen is therefore RECORDED in
the session slot and built in `exchange` on `INIT`. Passing screen data to
`offer` looks correct and is silently discarded.

⚠️ **A GROUP'S SELECTION IS A JOINED STRING, NOT A LIST.**
`options.py:parse_selection` reads it with `str(value).split("+")`, so `["12"]`
stringifies to `"['12']"`, parses to nothing, and the group is refused as
unanswered — a required group failing on a choice the diner *did* make. Caught
by a test, not by review.

### Not published

`cart_flow_v3_id` is provisioned as a DRAFT and `ORDERING_FLOW_V3_ENABLED` is
off. `ORDERING_FLOW_V3_PUBLISHED` is a second, separate flag because a draft
renders only for people holding a role on the Meta app: turning the feature on
sends the form to the rehearsal audience, and flipping the second one sends it
to diners. It can only be flipped honestly once the flow has been published,
and publishing is permanent — so the handset walkthrough comes first.

**2026-09-10, rehearsal:** `ordering-flow-v3-enabled` is `true` in Key Vault
(tagged `nokvo-environment=production`, the only thing that carries a secret to
the droplet). `ordering-flow-v3-published` is still absent, so the form is sent
in DRAFT mode and Meta delivers it only to people holding a role on the app.

⚠️ **A DINER WHO IS NOT A ROLE-HOLDER DEGRADES, IT DOES NOT BREAK.** Meta
refuses the send, `_send_address` catches it with every other flow failure, and
the ladder continues to v2 and then to fast checkout. That is the same
fall-through §103 built for a WABA not cleared for Flows, doing the same job
here for a different reason — which is why enabling a draft in production is
safe at all.

## 111. Riders move to the restaurant's own dashboard (2026-09-10)

The model was already there and well drawn — `delivery_partners`, deactivated
never deleted, one row per person per restaurant. What was missing is who could
touch it. The routes lived at `/api/admin/restaurants/{id}/partners` behind
`SuperAdmin`, and `app/api/admin.py` said exactly what would end that:

> ⚠️ HERE AND NOT IN THE MERCHANT CONSOLE … one rider list is not worth a
> console page nobody asked for; **when the console grows an operations screen
> this moves and the model does not.**

It has, and it did. A kitchen adds its own riders now, at
`/api/delivery/riders`, on the Delivery page under **Your riders**.

### Moved, not copied

The admin routes are gone rather than kept alongside. A roster the restaurant
maintains *and* NOKVO staff can also edit is two sources of truth for one fact,
and the audit trail stops answering "who added this person". Staff who need to
*see* a rider still have `delivery_runs` and the audit log; staff who need to
*change* one should be asking the restaurant to.

### The move changes the security shape, not just the address

⚠️ **THE CONSOLE ROUTES TAKE NO `restaurant_id` AND CANNOT.**
`app/core/tenancy.py` draws the line: admin routes authorise on *staff role* and
therefore may name a tenant; console routes derive it from the signed-in user
and have no parameter to tamper with. `tests/api/test_route_authz.py` walks the
assembled app and fails the build if any route outside `/api/admin` accepts one.

That is why the cross-tenant test had to change SHAPE rather than address. It
used to create another restaurant's rider through the API and then try to reach
it; there is no longer any request a signed-in owner can send that would put a
rider on another restaurant. The other rider is now inserted directly, and the
only tamperable input left — the id in the path — is the only thing still worth
testing. 404, not 403, for both "no such rider" and "not yours".

### "Rider", not "partner", on this surface

`/api/delivery/partner` already means the restaurant's **Pidge account** —
a username, a password and a wallet. Two nouns one letter apart on one router,
one a person and the other a billing login, is how somebody eventually disables
the wrong thing at seven on a Friday. The database keeps `DeliveryPartner`; the
API and the console say what a merchant would say. `app/schemas/rider.py` exists
to hold that rename in one place.

The card renders only while in-house delivery is on — a roster is meaningless to
a restaurant Pidge delivers for — and sits ABOVE the Pidge card, so the two are
never adjacent under one heading.

### Kept exactly as it was

Ten digits is enough: `to_e164` completes a bare local number rather than
refusing it, because the person typing is standing in a kitchen reading a
helmet, not reading a spec. Re-adding a deactivated number reactivates that row
instead of erroring about one the console never showed. Removing deactivates.
Every change is still audited — a rider list decides where food goes, and a
change nobody can attribute is one nobody can undo.

## 112. Pidge by API key, and a top-up button that 404ed (2026-09-10)

The console asked for a Pidge username and password, logged in with them, and
cached the opaque token that came back. It now asks for an API key, which
authenticates every call on its own — no login, no cached token, no expiry to
discover, and one fewer secret stored per restaurant.

### Proving a key without a login to prove it with

`/login` WAS the proof: `verify_credentials()` called it, and a bad password
came back as a failed login. A key has no such call, and §53's rule stands —
"a test written from a guess tests the guess". So the key is proven the way
every other contract in `pidge.py` was discovered: **send a deliberately
incomplete body and read Pidge's own answer back.**

The distinction is exact, and this module already documented it:

> the auth middleware runs before routing, so the symptom is "the entire API is
> 404/401" rather than anything about the token

A bad credential is a flat 401 on every route, including ones that do not
exist. So a key that authenticates **cannot** answer 401 — it answers the
validation error for the empty body. `POST /quote {}` and **anything that is
not a 401 is proof the key was accepted**, whatever else Pidge complains about.
That runs before anything is stored, so a wrong key is a 400 at connect time
rather than a row that silently never books.

⚠️ **"Bearer " is added only when missing.** The first of this module's four
traps is that `/login`'s token already begins with `Bearer `, and doubling it
401s everything. A key copied from the dashboard usually has no prefix; an
owner may paste one that does. Both must produce exactly one.

⚠️ **A 401 on a key is not retried.** The retry exists for a login token that
expired into a different one. A key cannot, so a second attempt sends the
identical header, earns the identical 401, and doubles the latency of every
genuine auth failure.

⚠️ **Legacy username/password still works, and removing it is a migration.**
An account attached before this change must keep booking until somebody
re-enters a key. `Pidge.configured` accepts either; nothing writes a username
again.

### The mask now shows the END of the credential

`f"{username[:3]}***"` was right for a login name and wrong the moment the
value became a secret: it handed the first three characters of an API key to
anyone who could open the page. `credential_masked` shows the last four —
enough for the person who pasted it to tell which key is stored, worth nothing
to anyone else — behind a fixed number of dots, so the length still leaks
nothing either way.

### ⚠️ The top-up button has been pointing at a 404

Found while adding the same link to the connect form. `pidge_topup_url` was
`https://pidge.in/login` and carried its own warning:

> ⚠️ UNVERIFIED — a starting guess … confirm the real path before this ships

It shipped anyway, and the console's "Top up on Pidge" button has been sending
restaurants to a dead page. Measured today: `https://pidge.in/login` → **404**;
`pidge.in`'s own Login link points at `https://dashboard.pidge.in/` → **200**.

The lesson is not "verify URLs". It is that **a comment saying a value is
unverified does not stop it shipping** — nothing failed, nothing alerted, and
the only reason it surfaced is that somebody happened to reuse the value. A
guess that must be checked belongs behind something that fails when it is
wrong, not behind a comment asking a future reader to care.

`topup_url` is now on `DeliverySettingsOut` as well as `PartnerOut`, because
the connect form needs it BEFORE an account exists: getting the API key means
going to Pidge first. The console renders that one value in both places, so
there is a single URL on screen.

## 113. One record of where the kitchen is (2026-09-11)

The Pidge connect form asked "Where you deliver from" — a place picker, a city,
a state, a pincode and a radius. The settings page had already asked for the
same place. Two records of one fact, and **the address a rider was actually
sent to was whichever got typed second.**

The cause was one line on the settings page. `PlaceDetails` comes back from the
picker carrying `formatted_address`, `city`, `state` and `pincode`; the handler
sent `latitude` and `longitude` and **discarded the rest**. So the address
existed, we had fetched it, and we threw away exactly the parts a courier's
create-order refuses to book without — which is why the delivery page had to
ask for them again.

Now: `restaurants` gains `pickup_address`, `city`, `state`, `postal_code`,
written from that same picker. `PartnerConnectIn` is an API key and nothing
else. `_coverage_from(restaurant)` builds Pidge's vocabulary in one place, and
an address sent alongside the key is ignored rather than honoured.

⚠️ **NOT `registered_address`.** That is the address on the GST registration —
a legal fact about the business, and frequently an accountant's office rather
than a kitchen. A rider sent there finds no food. Two addresses that are
usually different; two columns.

⚠️ **THE COVERAGE SNAPSHOT FOLLOWS THE ADDRESS.** `Pidge` reads
`CourierAccount.coverage`, so the account keeps a copy — and a copy that is
never refreshed means a kitchen that moved keeps having riders sent to where it
used to be. `set_location` rewrites it. The restaurant row stays the one
record; the snapshot is derived, in one function, so the two callers cannot
disagree.

⚠️ **CONNECTING WITHOUT AN ADDRESS IS REFUSED, NOT STORED.** A Pidge account
with no pickup point cannot quote or book, so accepting one buys a row that
looks connected and fails on the first real order — the same reasoning §73
gives for probing the credential before writing it. Connect time is the only
moment anybody is looking.

### The shape of the bug

Nothing was broken. Both forms worked, both saved, and a restaurant that typed
the same address twice never noticed. It only becomes visible when the two
disagree — and by then it is a rider standing at the wrong gate, which is not a
bug report anybody can trace back to a form.

**A duplicated question is a divergence waiting for a reason.** The fix was not
to sync the two; it was to notice that one of them already had the answer.

## 114. Idempotency audit (2026-09-11)

Asked before the pilot: how well does this survive being told the same thing
twice? Mostly very well, by construction rather than by care — and two gaps,
both on the money path, both now closed.

### What holds

**The mechanism is a constraint, never a lookup.** `IdempotencyGuard.claim`
inserts and lets the database refuse; two replicas handling one retry both pass
a check-then-act and exactly one wins an INSERT. Same idiom throughout:

| Guard | Stops |
|---|---|
| `uq_processed_provider_msg_id` | a redelivered "add 2 biryanis" adding four |
| `uq_active_cart_per_diner` (partial) | two active carts racing into existence |
| `uq_live_delivery_per_order` (partial) | two couriers carrying the same food |
| `delivery_runs` live index (partial) | two riders offered one order |
| `uq_wallet_entry_payment` | one Razorpay payment credited twice |
| `uq_topup_order` | one top-up order duplicated |
| `uq_notification_event_key` | one event emailed twice |
| `uq_message_usage_provider_msg_id` | one message billed twice |

**The order and the cart closure are one transaction**, with the outbox event
and the taste signal inside it — so there is no ordering in which an order
exists without its event, or an event survives a rolled-back order.

**The WhatsApp checkout is serialised four times over**: the `wamid` claim, a
`SELECT … FOR UPDATE` on the session, a single-use confirmation token compared
with `compare_digest`, and the cart's `ordered` transition. A second confirm
finds an empty slot because the drop is committed before the order is placed.

**Delivery status is monotonic** — a status no further along than the one on
the row changes nothing, which makes redelivered courier callbacks free.
**Provisioning matches flows by name**, so `repair_flows` can run every hour
without minting a second flow. **Adding a rider reactivates** rather than
erroring.

### ⚠️ Gap 1: `place_order` was check-then-act

Closing the cart in the same transaction stops anything checking that cart out
**afterwards**. It does not stop two placements that start at the same instant:
both read an active cart, both write an order, both set `ordered` — and
`uq_active_cart_per_diner` cannot refuse either, because it is partial and
neither row is left active.

The WhatsApp path never reached this, being serialised twice before it got
there. `POST /api/diner/order` has no `wamid`, no token, no lock and no
idempotency key — nothing at all. It is agent-authenticated rather than public,
which bounds the exposure; it does not remove it, and "double order" is the one
duplicate that costs a diner money.

`get_cart(for_update=True)` now takes a row lock, and `place_order` is its only
caller — every other call is a read and must not queue behind a checkout.

### ⚠️ Gap 2: a guard with nothing guarding it

`uq_live_delivery_per_order`'s predicate is a hand-written SQL string sitting a
few lines from `LIVE`, the tuple every query filters on. **Nothing connected
them.** Add a state to `DeliveryStatus`, put it in `LIVE`, forget the string,
and the index silently stops covering it — surfacing as a duplicate booking
somebody paid for, not as an error.

`tests/self_delivery/test_migration.py` already pins exactly this for
`delivery_runs`, and says why: *"One live-set definition, or the database
permits what the model forbids."* The **in-house rider** table was guarded. The
**paid courier** table was not.

Now tested — and the test was verified by breaking the predicate on purpose and
watching it fail, because a guard nobody has seen fail is a guess. It lives in
`tests/delivery/`, not `tests/cart/test_postgres_constraints.py` where it was
first written: that file skips without a Postgres connection, and a guard that
only runs on one developer's machine is not a guard.

### The pattern in both

Neither gap was a missing idea — the codebase already had the right idiom, and
had applied it to the neighbouring case. What was missing was the second copy.
**Protection stops at the boundary of whoever was thinking about it that day**,
so the useful question is not "is this idempotent" but "which of these two
identical things did somebody get to".

## 115. Security audit (2026-09-11)

Same question as §114, one layer out. The structural work is good; what it
lacks is anything that fails when a setting is wrong.

### What holds

**Tenancy is structural, not careful.** `tenancy.RestaurantId` derives the
tenant from the signed-in user and console routes take no `restaurant_id` at
all — and `tests/api/test_route_authz.py` walks the assembled app and fails the
build if one ever does. §111 showed this paying off: moving riders to the
console made a whole class of cross-tenant test *unwritable*, because there is
no longer a request that could express the attack.

**Webhooks fail closed, everywhere.** Meta's `X-Hub-Signature-256` is HMAC'd
and compared with `compare_digest`; Gupshup, Uber, Razorpay and the flow
endpoint each verify a high-entropy path token the same way. Every one of them
**refuses every request when its secret is unset** rather than skipping the
check — `razorpay_webhook_secret is unset; refusing every webhook`.

**Public capability tokens are treated as secrets.** Tracking and rider-run
tokens are HMAC-SHA256 hashed at rest, compared in constant time, TTL'd, and a
null hash never matches — "False by luck rather than by design" is called out
as the thing to avoid.

**Nothing logs a credential.** Every line naming one names the SETTING, never
the value, and `diagnose` reports presence and length only.

**The model cannot invent money or reach another tenant.** No command object
carries a price field, so an invented price is unrepresentable rather than
rejected; the model supplies words and `resolver.py` alone turns them into menu
ids, scoped by restaurant.

### ⚠️ The gap: `is_production` was consulted in exactly one place

One check, in `channels/base.py`, stopping dev message-blocking from applying
in production. **Nothing anywhere refused to START on an unsafe setting**, and
three could be true in production with nothing failing and nothing alerting:

| Setting | If wrong in production |
|---|---|
| `ALLOW_UNSIGNED_WEBHOOKS` | signatures unchecked — anyone with the URL posts orders as any restaurant |
| `fake` in `DELIVERY_PROVIDERS_ENABLED` | a courier that books nothing and reports success |
| `SECRET_KEY` unset | sessions signed per-process; no replica or restart can verify another's |

Each already carried a comment saying so. `allow_unsigned_webhooks` says "must
never be set anywhere Meta or Gupshup can reach". **A comment has never stopped
a deploy** — §112's 404 top-up URL shipped under one saying it was unverified.

`deployment.check_settings()` now refuses to boot, printed to stderr like
`WrongDeployment`, for the same reason: this is a message for somebody who has
just made a dangerous mistake and is staring at a terminal.

⚠️ **`fake` WAS IN THE PRODUCTION DEFAULT** — `["pidge", "shadowfax", "fake"]`,
and no Key Vault secret overrides it, so production ran on it. It reached
nothing without a `CourierAccount` row of its own, which made it one row of
depth rather than a live hole. Removed from the default; tests enable it in a
fixture, which is where a test dependency belongs.

### How this shipped without risking the thing it protects

A fatal boot check is itself a way to take production down. `SECRET_KEY` is not
among the production-tagged Key Vault secrets, so whether it reaches the
droplet through `.env.prod` was **unknown, not safe**.

So it went out in two steps: a read-only `diagnose settings` task first,
reporting the same verdict from inside the running container, and the fatal
check wired in only once that came back clean —

```
environment          production
delivery providers   ['pidge', 'shadowfax']
unsigned webhooks    False
secret_key           set (64 chars)
whatsapp_app_secret  set
✅ check_settings would allow this process to start
```

**A guard you have not watched pass is as untested as one you have not watched
fail.**

### Also fixed

`app/chat/idle.py` compared a live flow token with `==`. It only decides
whether to skip an idle reset, so the timing leak buys little — but every other
secret comparison in the codebase uses `compare_digest`, and an exemption that
depends on where the code sits today is one refactor from being cited as
precedent. Now constant-time, with no early exit across candidates.

### Not closed, and deliberately

Public discovery and history routes carry no rate limiter (seven other routes
do). That is a scraping and cost concern rather than an authorisation one, and
the right layer for it is the edge, not FastAPI — noted here so it is a
decision rather than an oversight.

## 116. The flow was fine. The WABA's payment method was not (2026-09-11)

"The WhatsApp flow is not working when I hit Place order." Three plausible
culprits, all ours, all wrong:

```
restaurant 1 — Nihar's Biriyani
  v3  enabled=True  flow_id=920651500668023  published=False
  v2  enabled=True  flow_id=2326389364768789
  919705636850  ->  v3 flow, opening on CART (draft)
```

Provisioned, enabled, cart valid, the right rung of the ladder chosen. Meta's
own answer:

```
OVERALL: BLOCKED
  FLOW      AVAILABLE
  WABA      BLOCKED
      [141006] There is an error with the payment method.
      fix: Please add a new payment method to the account.
  BUSINESS  AVAILABLE
  APP       AVAILABLE
```

**The flow is healthy and the account cannot send it.** `can_send_message` is
computed across four entities and every one of them has to be AVAILABLE; ours
fails on billing, which is a Meta Business settings problem and not a line of
code anywhere in this repository.

The diner-visible symptom is a fallback, not an error: the send raises, §103's
ladder catches it, and checkout degrades v3 → v2 → fast checkout → buttons
until something works. That is the ladder doing exactly its job — the diner
still gets to order — and it is also why this looked like "the flow silently
does not open" for days rather than announcing itself.

### What this says about the instrumentation

§68 built `FLOW_SKIPS` so "why is it not using flows" had a closed set of
answers, and it reported **nothing** here, correctly: no flow was skipped. One
was chosen, built, and refused at the wire by somebody else.

Every counter in this system measures OUR decisions. None of them could see a
verdict computed on Meta's side from a payment method, and no amount of local
logging would have produced it. `diagnose checkout` now asks Meta directly and
prints the failing entity and its suggested fix, beside our own reasoning.

⚠️ Two lessons, and the second is the general one:

1. **`order_flow_v3.offer` had four silent `return None`s** and called
   `_flow_skipped` for none of them — §68's mistake, reintroduced by me in
   §110. Now recorded.
2. **An instrumented system can still be blind to the answer**, because the
   thing that failed was not a decision it makes. When every counter reads
   clean and the behaviour is still wrong, the next question is not "which
   counter is missing" but "whose decision was this".

## 117. v3 published (2026-09-11)

`NOKVO Dine order v3` — `920651500668023` — is PUBLISHED, and
`ORDERING_FLOW_V3_PUBLISHED` is true, so sends no longer carry `mode: draft`.

**The draft was the blocker, not the billing.** §116 found `can_send_message:
BLOCKED` on a failed payment method and stopped there. That reading was
incomplete: error 141006 says *business-initiated conversations*, and tapping
"Place order" is a reply inside the 24-hour service window, which is not one.
The account is `ACTIVE`, `APPROVED`, verified, GREEN and `CONNECTED`. Meta's
aggregate verdict was right about the WABA and wrong as an explanation of this
symptom, and the aggregate is what got quoted.

⚠️ **The billing error is still real** and still blocks template sends. It is
not fixed by anything here.

### The rehearsal that could not happen

§110 said publishing waits for a handset walkthrough, and §103's rule is that a
DRAFT "renders for anyone holding a role on the app — that is the rehearsal, and
it is the only one available". It was not available: draft delivery matches the
RECIPIENT's number against an app role, and the owner's WhatsApp number holds
none. So the rehearsal was gated behind the state it was supposed to precede.

What stood in for it: Meta accepted all four screens with zero validation
errors, the preview rendered the pooled radio/checkbox construct correctly, and
ADDRESS and CONFIRM are v2's own published definitions reused verbatim rather
than copied. Thin, and named as thin.

⚠️ **The real safety net is the flag, not the rehearsal.**
`ORDERING_FLOW_V3_ENABLED` turns v3 off in one secret and one deploy, and the
ladder degrades v3 → v2 → fast checkout → static → buttons with every rung
working without the one above. Publishing is permanent; USING the published
thing is not. That asymmetry is what made this safe to do on thin evidence, and
it is the argument to check before publishing anything else.

### Two tool gaps this exposed

- **`flows._meta_status` inspected four flow columns** and knew nothing about
  `cart_flow_v2_id` or `cart_flow_v3_id`, so `flows status` under-reported and
  `flows publish` — whose draft set is that dict — could not publish checkout
  at all. §68's shape a third time: the id was stored, so nothing looked wrong.
- **Publishing had no path that was not a shell on somebody's laptop.**
  `repair.yml` refuses to publish by design and should keep refusing; the
  `Publish flows` workflow does not weaken that rule, it moves where the person
  types. The literal word `PUBLISH`, a dry run recorded in the same log, then
  `--yes`.

## 118. Every endpoint-backed flow has been failing at the wire (2026-09-11)

A screenshot settled what three rounds of API archaeology had not. The bot
answers "Place order" with a chat prompt asking for an address — the BOTTOM of
§103's ladder, reached only after v3, v2 and the static flow have all failed.
And the buttons message and the menu list beside it delivered perfectly, so
this was never "the account cannot send".

The container log, once asked:

```
(#131009) Parameter value is not valid
Unexpected key "flow_action_payload" when "flow_action" is "data_exchange".
```

⚠️ **META REJECTS THE KEY'S PRESENCE, NOT ITS CONTENTS.** `payloads.flow`
shipped `{"screen": screen}` for live flows, reasoning that a data-exchange
open "carries no baked DATA — the endpoint answers with it". The data half was
right and the conclusion was half-applied: the endpoint answers with the SCREEN
too, in its INIT reply, so there is nothing left for the key to carry.

**This broke every endpoint-backed flow in the product** — the tracker from
§68, checkout v2 from §103, checkout v3 from §110 — from the day each shipped.
The static flow was broken independently and differently:

```
Specified screen ADDRESS is not allowed as first screen of this flow.
Allowed screen name is: CART.
```

Its published JSON carries `routing_model: null`, so Meta infers the entry from
the first screen in the array and refuses any other. `_send_address` had asked
for ADDRESS since it was written.

### Why none of it was visible

**The ladder worked.** Every rung caught its `SendError`, logged it, and
degraded to the next surface, exactly as §103 designed. The diner always got
*something* — a chat prompt instead of a form — so nothing looked broken,
`FLOW_SKIPS` stayed silent (correctly: nothing was skipped, four things were
chosen and refused), and §114's audit found the ladder and called it a
strength.

⚠️ **A FALLBACK THAT WORKS IS HOW A BROKEN RUNG STAYS BROKEN.** The property
that keeps checkout alive when a flow is unprovisioned is the same property
that hides a flow that is provisioned and refused. The ladder needs an alarm on
DEPTH — "we reached rung four" is an incident even when rung four succeeds —
and it did not have one.

### Why the tests passed

Every one of them asserted `flow_action_payload["screen"]`. They passed because
nothing in the suite talks to Meta: the payload was well-formed by our own
definition of well-formed, and the only authority on the real shape refuses it.
`tests/channels/test_flow_payload.py` now asserts the refusals we actually
received rather than a reading of the documentation — §53's rule, applied to a
payload rather than an endpoint.

### And the three wrong answers before it

§116 blamed a failed payment method (`can_send_message: BLOCKED`, error
141006). §117 corrected that to "the draft was the blocker". Both were readings
of API metadata that were *true* and not the cause: the billing error is real
and blocks business-initiated conversations; the draft was real and gated the
handset rehearsal. Neither produced the 400.

The log line existed the whole time. **Three rounds of inference lost to not
reading the error the system had already written down** — and the `send-errors`
task that found it took ten minutes to build.

## 119. The first screen must be a root (2026-09-11)

The flow arrived, opened, and said "Something went wrong. Try again later."
Meta's own words, once the endpoint logged them:

```
The first screen -[CART] that was provided with response already have
incoming nodes found in the routing model
```

⚠️ **AN INIT REPLY MAY ONLY NAME A SCREEN WITH NO INCOMING EDGES.** §110's
routing model was `OPTIONS → CART → ADDRESS → CONFIRM`, so CART had an incoming
edge — and CART is precisely where a cart whose dishes ask nothing has to open.

That breaks the idea the whole design rested on. §110 avoided the forbidden
`If` construct by **choosing the entry screen at send time**, and that is only
expressible when every candidate entry is a root. One of them was not, and
nothing local could have told us: the JSON is valid, Meta's validator accepts
it, and the refusal exists only at the moment a diner opens the form.

### The fix, and why it reads better

CART is now the single root, and the fork moved one screen later — the endpoint
answers CART with OPTIONS when the cart asks questions and with ADDRESS when it
does not. The conditional still lives in the endpoint rather than in Flow JSON,
which was always the point.

It is a better order anyway: **quantities, then how you want it, then where it
goes** — rather than being asked about spice before seeing what is in the order.

### It cost a published flow object

`NOKVO Dine order v3` (920651500668023) is PUBLISHED and therefore frozen, so
it cannot be corrected — only replaced. `NOKVO Dine order v3.1` is the same
design with a routing model that can actually run. The module stays
`order_flow_v3.py`: the DESIGN is the third generation, and this is its second
Meta object.

⚠️ **`_provision_order_flow_v3` used to return the moment an id was stored**,
which would have pinned every tenant to the broken object forever. It now asks
Meta what that id is actually called and re-provisions when the name has moved
on. A version bump looks exactly like a stale name, so this self-heals the next
one — §68's lesson in its most literal form: **a stored id is not a usable
flow.** It answers "still ours" when it cannot ask, because re-minting a good
flow is worse than keeping a stale id.

### The count, and what it says

Four wrong answers preceded this one: a payment method, a draft status, an
unverified inference about service windows, and finally the send payload —
which was real, and fixed, and still not the last thing wrong. Each was a
reading of metadata rather than of an error.

**Every one of them would have been skipped by reading the log first.** The
endpoint had no logging on its exchange path at all, so the first four rounds
were spent inferring in the absence of the one artefact that names the cause.
The lesson is not "log more". It is that **an unlogged failure path will be
diagnosed by guesswork, and guesswork is confident, plausible and wrong.**

### §119 postscript: what it took to land (2026-09-12)

`NOKVO Dine order v3.1` — `1787675402657355` — is PUBLISHED, provisioned, and
the ladder reaches it for every diner with a cart:

```
v3  enabled=True  flow_id=1787675402657355  published=True
918688442797  ->  v3 flow, opening on CART (the routing model's only root)
919705636850  ->  v3 flow, opening on CART (the routing model's only root)
```

Two more things had to be fixed to get there, and both were the same shape as
the bug itself — **a check that could not see the case it was written for.**

⚠️ **`repair_flows` computes `missing` from `not getattr(account, attr)`**, so
a STALE flow — id set, name moved on — is invisible to it by construction. The
name check landed inside `_provision_order_flow_v3`, which `repair_flows` only
calls for a MISSING flow, so it never ran and the repair reported "nothing
missing" twice in a row. It now runs beside `_repair_tracking_endpoint`, which
is already positioned there for precisely this reason and says so.

⚠️ **`diagnose checkout` was not read-only.** `_rung` called
`order_flow_v3.offer` to work out which rung a diner would reach — and `offer`
mints a single-use flow token and writes it over the session slot. A diner with
a form open on their phone would have had it invalidated by somebody running a
diagnostic. `diagnose.yml`'s contract is that every task in it is read-only,
and that contract is the only reason it is safe to hand to anyone who can
dispatch a workflow. It now reads the same gates instead of running them.

The pattern across all three: **the instrument shared the blind spot of the
thing it was measuring**, because both were written by the same person on the
same day with the same assumption in mind.

## 120. The server was healthy the whole time (2026-09-12)

"Still showing something went wrong." Every configuration check passed — and
they had passed the previous four times too, which is why they were worth
stopping to distrust.

So the untested half got a client. `diagnose flow-exchange` drives a real
diner's checkout the way a phone does, minus the crypto: the transport is
already proven (a garbage body earns 421, a wrong token 403), so what was
never exercised is the HANDLER, and the handler takes a decrypted request.

Against production, on a real cart:

```
1. -> CART       27 keys  ok
2. -> ADDRESS     5 keys  ok
3. -> CONFIRM     5 keys  ok
```

Every screen's data matches what the screen declares, every declared type
matches the value sent, no empty strings (invalid since Flow JSON 6.0 and
rendered as an error rather than a blank). **The endpoint is fine.**

### So what fails

⚠️ **A WHATSAPP FLOW MESSAGE EMBEDS THE FLOW ID IT WAS SENT WITH, AND LIVES IN
THE CHAT FOREVER.** §119 replaced the flow object because a published one
cannot be corrected. The old object is still `PUBLISHED`, still in the chat
history, and its only root is `OPTIONS`:

```
old  920651500668023  routing OPTIONS -> CART -> ADDRESS -> CONFIRM   root: OPTIONS
new  1787675402657355 routing CART -> [OPTIONS, ADDRESS] -> CONFIRM   root: CART
```

Our INIT answers `CART`. For the old object CART is not a root, so Meta refuses
it — **every tap on a pre-fix message fails permanently, and no change to the
running code can make it work.** The fix is to send a fresh message.

### Why this was worth a section rather than a shrug

The symptom is identical to a real bug and the evidence points the wrong way:
the diner sees a broken form, the logs show a healthy endpoint, and every
status check is green. That is a full day of looking at correct code.

The slot now records `flow_id` at send time, and INIT logs loudly when the
message was minted for a different object than the tenant now uses. It is
still answered — best effort beats a deliberate dead end, and a superseded
flow whose shape happens to match will still open.

### The shape of the whole episode

Six diagnoses, five wrong: a payment method, a draft status, a service-window
inference, the send payload (real, fixed, not last), the routing model (real,
fixed, not last) — and finally a stale message carrying a frozen object.

Each wrong answer was **a true fact that was not the cause.** The pattern that
would have shortened it: every one of the first five came from reading METADATA
about the system, and the two that were real came from reading what the system
or its client actually SAID. Metadata tells you what is configured. Only an
error tells you what happened.

⚠️ And the diagnostic that finally worked had to be built twice, because
`_rung` called `offer` — which mints a token and overwrites a live slot — and
the first `flow-exchange` harness invented a second session row for one diner,
which `uq_diner_session_per_restaurant` refused the moment the handler
committed. **A tool that inspects a system has to obey the system's own rules**,
and both of those were rules this codebase had already written down.

## 121. The endpoint was never the problem, and neither was the flow (2026-09-12)

"Still says something went wrong." §120 answered that with "a stale message
carrying a frozen object — send a fresh one", which was true and, once again,
not the whole cause. So this round asked a different question: **not "is the
system healthy" but "can the thing the diner is actually holding be answered".**

Everything on Meta's side checks out, and now there is a tool that says so
rather than a chain of inference:

```
checkout v3 1787675402657355
  name        NOKVO Dine order v3.1
  status      PUBLISHED
  endpoint    matches this tenant's
  JSON        identical to this checkout's definition ✅
checkout v2 2326389364768789
  name        NOKVO Dine order v2
  status      PUBLISHED
  endpoint    matches this tenant's
  JSON        identical to this checkout's definition ✅
```

⚠️ **NOTHING HAD EVER READ THE PUBLISHED FLOW BACK.** `flow-exchange` validates
every answer against `v3.flow_json()` — the definition in the current checkout —
so it can only ever agree with itself. A published flow cannot be updated, only
replaced, so **every edit to `flow_json()` after a publish widens a gap in
silence**: Meta accepts our JSON, the suite passes against our JSON, and the
object in the diner's chat is the one from before the edit. `diagnose
flow-published` downloads the FLOW_JSON asset Meta serves and diffs it — routing
model, roots, screens, and per-screen data keys and types. Today it is clean.
That is the point: it is now a fact rather than an assumption.

### The bug: every checkout message but the newest was a dead end

`flow_v2_token` is ONE COLUMN. `offer` overwrote it on every send, `submitted`
clears it before placing, and `idle._forget` clears it on a reset. So at most
one "Place order" button per diner was ever live — and a diner who asked to
check out twice had two buttons in the chat, one of which could never work.

What happened to a dead one is the part that hid it:

    token matches no session  ->  fell through to the TRACKER
                              ->  {"screen": "TRACK"}  (its "order not found")
                              ->  the checkout flow has no TRACK screen
                              ->  Meta refuses  ->  "Something went wrong"

⚠️ **AND NOTHING WAS LOGGED, BECAUSE NOTHING RAISED.** §119 put
`log.exception` on the exchange path, which fires only on an exception. This
answered successfully with a screen from the wrong flow. Every log line in
`api/flows.py` fires on a failure, so a request that was ANSWERED left no trace
at all — the endpoint reads perfectly healthy while it is handing out a refusal.

The tracker's fallback was never really for the tracker: `tracking.resolve` has
**no TTL by design** — "a rider's link is a key, this one is a receipt" — so a
tracking token stops resolving only if the order itself is gone. The realistic
traffic reaching that branch was dead checkout tokens the whole time.

### The three changes

**The tracker is reached only when the token resolves to an order.** Anything
else is logged as the error it is and fails as an exchange. A dead end is still
a dead end — with no session and no order we cannot even say which diner is
holding the message, let alone which flow it belongs to — but it is a findable
one now.

**One live checkout token per diner, not one per send.** Rotation bought
nothing: what stops a double submission is `submitted` clearing the token
BEFORE it places anything, which is untouched. What it cost was a dead button
per resend. A stale button now opens the CURRENT cart, which is right — every
screen is built from live state when Meta opens the form, and none of it was
ever baked into the send. Reused only while a v3 form is the one open, because
the SLOT is what tells the endpoint which handler owns a request.

**Every successful exchange logs what it was asked and what it answered.**

### And an instrument that was answering its own question

`diagnose checkout` read `FLOW_SKIPS` from `app.core.observability.REGISTRY` —
a plain in-process `CollectorRegistry`. `python -m app.diagnose` is a DIFFERENT
PROCESS from the uvicorn worker serving diners, so it collected the counters
this command had incremented, which is always none of them. It printed
"none — either no checkout has been attempted, or every one of them sent a
flow" on every run ever made, including runs where the server had recorded
skips. It scrapes the server's own `/metrics` now.

⚠️ Fourth time in four sections: §119's `repair_flows` could not see a stale
flow, §119's `diagnose checkout` was not read-only, §120's `_rung` minted a
token, and this. **An instrument written beside the thing it measures inherits
its assumptions.** The test that catches it is not "does the tool run" but
"has anyone watched it report the state it exists to find".

### `diagnose flow-message`

The new task answers the question none of the others do — whether the message
already sitting in a diner's chat can be matched to anything:

```
918688442797
  live checkout token   yes
  open slot             v3 on CART
  minted for flow       1787675402657355
  ✅ a tap on the newest checkout message resolves
917030919545
  live checkout token   NO
  ⚠️ EVERY checkout message in this chat is dead. Send a fresh one.
```

A dead tap and a broken endpoint are the same sentence on the handset. This is
the line that separates them.

### Still true, still not the cause

The WABA's `can_send_message` is still `BLOCKED` on error 141006, a failed
payment method. It blocks business-initiated conversations; tapping "Place
order" is a reply inside the service window. §116 quoted it as the answer and
was wrong; it is recorded here so the next person does not quote it either.

## 122. Eight checks green, and the request never arrives (2026-09-12)

"Place order", error the instant it is tapped, no form ever drawn. That last
detail is the one that matters, and it took asking for it: **an endpoint-backed
flow that fails before rendering is a flow Meta refused to open**, and Meta
refuses before it calls us.

Everything on our side of the boundary is now checked directly rather than
inferred, and all of it passes:

| Checked | Answer |
|---|---|
| every flow object on the WABA | six, all `PUBLISHED` |
| v3.1 / v2 published JSON vs `flow_json()` | byte-identical |
| `endpoint_uri` Meta holds | `https://dine.nokvo.org/api/webhooks/flows/…`, correct |
| endpoint from the open internet | 403 / 400 / 421 exactly as designed |
| Flow encryption key | Meta says `VALID` |
| flow rendering | Meta's own preview draws every screen |
| sends | no failure in three hours |
| **requests from Meta when tapped** | **none, in over two hours** |

⚠️ **AND THE SILENCE WAS VALIDATED BEFORE IT WAS BELIEVED.** "No activity
logged" is worthless from an instrument nobody has watched succeed — §121's
`FLOW_SKIPS` reader printed "none" for its whole life. So the endpoint was
POSTed from a laptop on the open internet, and the refusal came back in the log
within the second:

```
{"event": "rejected flow request: unknown path token",
 "logger": "nokvo.api.flows", "timestamp": "2026-09-12T10:50:48Z"}
```

The pipeline works, the grep works, the endpoint works. The diner's taps are
not arriving.

### Two checks that were agreeing with themselves

**`endpoint_uri` was compared, not printed.** Meta's copy was written by
`_tracking_endpoint` at provisioning time and ours is `_tracking_endpoint`
right now — both from `PUBLIC_BASE_URL`. A wrong base url agrees with itself
and reports "matches", which is precisely the failure that check exists to
find: an endpoint Meta calls faithfully and we never hear from. It prints the
value now.

**Meta's preview renders `__example__` data, not the endpoint's.** The CART
screen came up with "Chicken 65 — ₹320" and "Total ₹420" and it looked like a
live cart. Those are the literal `__example__` values in `_cart_screen()`. It
proves the LAYOUT is valid — worth having, and it is why validation errors and
empty-string bindings are now ruled out — but it is not a test of the endpoint,
and reading it as one would have been the seventh wrong answer.

### What is left, and it is not code

The only red light anywhere is Meta's own, and it is the one §116 found and
§117 talked itself out of:

```
can_send_message: BLOCKED
  WABA  [141006] There is an error with the payment method.
```

§117's correction was that 141006 blocks *business-initiated conversations*,
and tapping a button is a reply inside the service window. That argument was
about SENDING, and sending demonstrably works — no send has failed in hours.
Whether the same aggregate gates a flow being OPENED was never established
either way, and every alternative has now been eliminated by direct evidence.

⚠️ **THE READING WAS DISMISSED ON AN UNTESTED DISTINCTION.** It is back to
being the leading candidate, not because new evidence supports it, but because
everything that displaced it has been ruled out. Fixing the payment method is
now the next move, and it is a Meta Business Settings problem.

### Also worth ruling out before the next round

`bot_enabled` was switched OFF from the console five times this morning, and
was off during testing — while it is off the bot answers nothing, so no fresh
checkout message can be sent and only old buttons remain to tap. And the chat
under test was paused by `gate.pause` because **the business number was seen
sending a message by hand**, which is what a self-chat from the WhatsApp
Business app looks like from here. A flow sent from a number to itself does not
open, and it would look exactly like this.

## 123. `account.restaurant` (2026-09-12)

The seventh diagnosis, and the first one that came from an exception rather
than from a reading of metadata:

```
File "/app/app/chat/order_flow_v2.py", line 246, in exchange
    restaurant = account.restaurant
AttributeError: 'WhatsAppAccount' object has no attribute 'restaurant'.
Did you mean: 'restaurant_id'?
```

`WhatsAppAccount` has no such attribute — no column, no relationship. **Every
diner who reached the delivery address screen and submitted it got a 500 out of
the flow endpoint and "Something went wrong" on the handset**, from the day
that line was written. It is loaded from the database now.

⚠️ **IT SURVIVED BECAUSE BOTH CALLERS INVENTED THE ATTRIBUTE FIRST.**

```
tests/cart/test_order_flow_v2.py:191    row.restaurant = restaurant
app/diagnose.py:403                     a.restaurant = restaurant
```

The second of those is §120's `flow-exchange` harness — the one built
specifically to test "the one path nothing could reach", which then printed

```
1. -> CART       27 keys  ok
2. -> ADDRESS     5 keys  ok
3. -> CONFIRM     5 keys  ok
```

and concluded **"The endpoint is fine."** It was not fine. The harness repaired
the object, exercised the repaired world, and certified the code that depended
on the repair. §119's rule for `_rung` was that a diagnostic must not run code
that WRITES; this is its other half: **a diagnostic must not hand the code
under test a world production never provides.**

And no test called `exchange` at all. `test_order_flow_v2.py` asserted `offer`
and the flow JSON — the send side and the shape — and never once ran the
handler that answers. There is a test now, driving the real dispatch with a
plain account row, and it fails with the production `AttributeError` when the
fix is reverted. Which is the only evidence that a regression test is one.

### How it was finally found

By reading the log. §121 added one line to `_exchanged` — what we were asked,
what we answered — and §122 proved that instrument worked by POSTing to the
endpoint from a laptop and watching the refusal appear. With that in place the
next real tap wrote its own traceback, naming the file, the line and the
attribute.

Seven diagnoses: a payment method, a draft status, a service-window inference,
the send payload, the routing model, a stale message, and this. **The first six
were readings. This one was an error message.**

### Also fixed: filling in a form counted as silence

Opening a Flow and moving between screens sends nothing to the messages
webhook — every tap arrives at the flow endpoint instead — so
`last_diner_message_at` stood still for as long as somebody took over the form.
Fifteen minutes of that and `idle.reset_if_idle` fires on their next message
and drops the cart they were mid-way through ordering. Caught doing exactly
that, thirteen seconds after the diner moved from CART to ADDRESS:

```
11:35:41  flow exchange: INIT -> CART
11:35:48  flow exchange: CART -> ADDRESS
11:36:01  forgot an idle order for restaurant 1: 1 lines dropped
```

`idle.still_working` already covered a completed submission arriving as an
`nfm_reply`. The endpoint now stamps the session on every exchange, which is
the other half of the same rule.

### And what §122 got wrong

§122 concluded the request "never arrives" and put the WABA payment block back
as the leading candidate. That was true of the taps it looked at — old messages
with rotated tokens, sent while `bot_enabled` was off — and wrong as a verdict.
Once a fresh message was sent to a live session, the requests arrived
immediately and the endpoint answered CART and ADDRESS correctly before dying
on the submit. ⚠️ **An absence of traffic is a fact about the messages that
were tapped, never about the system.**

## 124. Payment before anything (2026-09-13)

Subscription billing moved from Razorpay to **PayU**, and two decisions that
were already written down were reversed to do it. Both reversals are recorded
here because the arguments they overturn are good ones, and the next person to
read `app/models/subscription.py` will otherwise re-derive them.

### What was already built

Most of the pricing surface existed. `app/models/plan.py` held the closed
five-plan catalog; `PlanPicker.tsx` was already step 4 of the wizard;
`POST /restaurants/onboard` already wrote a `Subscription`. What did not exist
was anything that touched money: **no checkout surface at all** — the mandate
endpoint had zero frontend callers — and no `BillingReconciler`, which was named
in two docstrings and nowhere else.

⚠️ **Razorpay had never processed a rupee**, which is the only reason this
change could drop columns and a table instead of carrying them. No account, no
keys, no charge, `plans` empty everywhere. `e41a7c9b8d35` states the two
`SELECT count(*)` queries that must return 0 before it is run anywhere that was
not covered by that.

### PayU does not debit for you, and that is the whole design

Razorpay Subscriptions ran its own timetable and told us afterwards. PayU's
standing-instruction model does nothing unless asked, **twice, in the right
order**: `pre_debit_SI` at least 48 hours ahead (30 days at most), then
`si_transaction` on the day. A subscription with no runner behind it collects
the consent transaction and then silently nothing, for the length of the term.

So `BillingReconciler` is finally real (`app/billing/reconciler.py`), on
`wallet/warn.py`'s skeleton, advisory-lock namespace `0x4E4B5307`, five passes:
chase a mandate the owner approved after closing the browser, schedule a due
cycle, notify, debit, settle. It is the tenth loop and the slowest at 15
minutes, because nothing behind a 48-hour notice is urgent to the minute.

⚠️ **PayU HAS NO REMOTE PLAN OBJECT.** `si_details` carries the amount and the
cycle inline on the mandate, so `plans`, `app/billing/sync_plans.py` and
`app/billing/plans.py` were all deleted. The risk they guarded — a test
credential in production — did not go with them: it moved to `PAYU_MODE` in
`deployment.check_settings()`, where it is **fatal** rather than advisory,
because answering it needs no network call. It refuses **both** directions, and
the second is the worse one: production on `test` puts a real restaurant through
a checkout that collects nothing, and development on `live` lets a laptop charge
a real card.

### Reversal 1: `pending_mandate` no longer serves

`app/models/subscription.py` argued at length that a restaurant should trade
while its mandate was unapproved — UPI Autopay is confirmed on the owner's phone
minutes or a day later, and refusing to finish onboarding would strand a kitchen
whose owner was standing right there. §71.6 said the same.

Plan choice and a successful payment are now a **required onboarding step**.
`SERVING` drops `pending_mandate`, and the one line of code that implements the
gate is that tuple.

⚠️ **BUT `past_due` STAYED IN `SERVING`, AND THE TWO HALVES OF §71.6 HAVE COME
APART.** A charge that fails later still does not switch a live kitchen off: a
bank outage is not a decision to stop paying, and it is the diners who would
notice first. The distinction worth holding is **entry is gated, continuation is
not** — and they are different questions, asked at different moments:

| question | answered by |
|---|---|
| may a kitchen KEEP working? | `Subscription.serving` / `SERVING` |
| may a kitchen OPEN, first time? | `app/billing/golive.py:ready_to_open` |

Conflating them is what made the two decisions look incompatible.
`golive.open_if_ready` is **one-way**: nothing in `app/billing/` ever writes
`accepts_orders = False`, which is the mechanism by which §71.6 survives. Two
writers call it — terms acceptance and a captured charge — so whichever fact
lands second opens the kitchen and neither opens it alone.

⚠️ And it is keyed on a **collected charge**, not on `status == active`. A
status is a summary somebody could set; `charges_collected` only ever moves on a
verified PayU capture with a `mihpayid` behind it.

### Reversal 2: the restaurant is created before Meta

`app/api/admin.py` had deleted the plain-create route because it let a rep make
a restaurant with no WhatsApp connection — one that cannot take an order,
occupying a slug, appearing in the list as though it were real. Onboarding
became a single atomic call so an abandoned popup left nothing behind.

A payment needs something to be paid for. `POST /api/admin/restaurants` is back,
and `POST /restaurants/{id}/whatsapp/connect` is the other half, refusing with
409 until `golive.paid`. ⚠️ **The gate is server-side; the wizard's own check is
a convenience.** Meta is not called for an unpaid restaurant, so a single-use
code is never spent on one that cannot then be opened.

⚠️ **THE OLD OBJECTION WAS TRADED, NOT ANSWERED, AND THE BILL COMES AS SQUATTED
SLUGS.** `restaurants.slug` is unique and frozen after creation, so a rep who
stops at the pay step takes "deccan-dum-house" forever and the second attempt
409s on a collision nobody can explain. `OnboardingReconciler._reap_abandoned`
deletes rows older than 24 hours with no WABA, no collected charge and
`accepts_orders` false. All four conditions, because it deletes: a restaurant
that paid and stalled at Meta is a support conversation, not litter.

⚠️ **One consequence is not mitigated and should be known: money is collected
before Meta's grant is known.** If the popup then fails, that is a refund
conversation on day one, and there is no refund code. The window is minutes and
the rep is present, and every cheap refusal now runs before the money rather
than merely before Meta — but PayU's `cancel_refund_transaction` is what a
future fix would use.

### The billing anchor moved, so the terms were reissued

The pricing sheet said "billed monthly on the 1st", and `terms/v1.md` said it to
the owner. Anchoring on a calendar date forces either proration — which would
make ₹7,500 stop being the only number in the system — or a part-month for
whoever joins on the 28th. The anchor is now the **consent date**, and the
invariant is one line: cycle *n* debits on `consent_date + n months`, clamped to
the end of a short month and not un-clamped afterwards.

⚠️ **`CURRENT_VERSION` WAS BUMPED TO `v2` RATHER THAN EDITING `v1` IN PLACE.**
Three sentences stopped being true: "nothing is collected upfront" (the first
month is taken at signup), "billed on the 1st", and the absence of any statement
that service starts on payment. Editing the old text would have changed what a
past accepter agreed to, which is the one thing a versioned agreement exists to
prevent.

### The traps this cost

1. ⚠️ **PayU speaks rupee decimal strings and the hash covers the STRING.**
   `str(paise / 100)` gives `"7500.0"`, which is a different string from
   `"7500.00"`, hashes differently, and is refused with a message that names no
   field. `payu.amount_field` does it with `divmod` and nothing else may.
   Reading back, `int(float("0.29") * 100)` is **28** — right for ₹7,500.00, so
   a casual check passes and only the untested amounts are wrong. `Decimal`, at
   the one boundary where money arrives as text.

2. ⚠️ **The pipe count.** The SI chain is
   `key|txnid|amount|productinfo|firstname|email|udf1..udf5||||||si_details|SALT`
   — ten consecutive empty fields between `email` and `si_details`, which is
   **eleven separators, not twelve**. The first draft of
   `tests/billing/test_payu_hash.py` wrote twelve and disagreed with correct
   code. The vectors are built from `"|" * 11` now, because a literal run of
   pipes cannot be counted by eye.

3. ⚠️ **`unique=True` on an `add_column` inside `batch_alter_table` emits an
   unnamed constraint**, which alembic refuses outright — and which could not be
   dropped again in `downgrade()` anyway. Uniqueness arrives as a named index.
   Caught by the migration test, which is the reason to have one.

4. ⚠️ **The partial index had to cover every pre-capture status, not just
   `captured`.** An earlier draft guarded only captured rows. That would have
   permitted two attempts to be SUBMITTED to PayU — PayU debits twice, the
   second capture merely fails to RECORD, and the database looks serene beside a
   statement showing the money gone twice. The row must be claimed **before** the
   money moves.

5. ⚠️ **`in_quiet_window` converts to IST before comparing.** NPCI's peak-hour
   windows are Indian local times; comparing them against a UTC clock is wrong by
   5h30 and accidentally right for part of the day, so it passes a casual test
   and fails in production twice a day. The windows **defer** a UPI debit, never
   fail it — NPCI asks, it does not refuse — and `quiet_windows_leave_room()`
   asserts the constants can never grow to starve a debit.

6. ⚠️ **The 48 hours is measured from our own `notified_at`, never from the
   schedule.** A notice sent late must move the debit date, not let it run on
   time; the bank counts from the notice it received.

### Verified against live PayU test credentials (2026-09-13)

Test key `AaVnpi` was wired into `backend/.env.dev` and both hash chains were
put to PayU itself. **Every result below has a negative control**, because "PayU
accepted it" proves nothing unless PayU also refuses what it should.

| probe | result |
|---|---|
| `verify_payment`, correct salt | `0 out of 1 Transactions Fetched Successfully` |
| `verify_payment`, one character of the salt changed | **`Invalid Hash.`** |
| `_payment` consent form, untouched | **302 → `apitest.payu.in/public/#/…`** |
| same form, `amount` edited after signing | refused |
| same form, `si_details` edited `MONTHLY`→`DAILY` | refused |
| same form, `hash` replaced with zeroes | refused |

So: **the salt is right — there is no v2 problem** — and both chains are
correct, including the 17-pipe SI request chain and `si_details` byte-identity
between the hash and the form field. The two tamper refusals are the ones worth
keeping: a browser cannot edit the price or the recurrence of a mandate.

#### Driving a real consent transaction

A signed form was POSTed and the browser followed PayU's redirect to the hosted
checkout. PayU rendered our `si_details` back to the payer exactly as intended:

```
Total Payable            ₹ 7500
Maximum Mandate Amount   ₹ 7500
Mandate Frequency        every month
Start Date               13 Oct 2026
End Date                 13 Sep 2027
```

⚠️ **`Total Payable` AND `Maximum Mandate Amount` ARE SHOWN AS SEPARATE LINES,
AND BOTH SAY ₹7,500.** That is the strongest evidence yet that a consent
transaction debits the full amount rather than authorising zero — PayU is
presenting a charge now AND a recurring ceiling, not a ceiling alone. The
recurrence starts a month later, which is what `payment_start_date` computes.

A UPI attempt against the sandbox VPA `anything@payu` failed at the bank leg —
expected, since a real Autopay mandate is approved in the payer's app and a test
VPA has no app behind it. **The failure was worth more than a success would have
been**, because `verify_payment` on it returned a complete real payload, and two
of its fields were not what the code assumed.

⚠️ **THE PROBE FOUND TWO BUGS THAT NO OFFLINE TEST WOULD HAVE.**

**One — PayU reports "I have never heard of this transaction" as a VALUE**, not
as an absent key:

```json
{"transaction_details": {"nokvo-probe-0001":
   {"mihpayid": "Not Found", "status": "Not Found"}}}
```

`read_transaction` checked only whether the key was present, so it returned a
truthy dict and the reconciler concluded a transaction existed. That made the
`found is None` branch in `_settle_pending` **unreachable** — its comment says
"PayU has no record, so the debit never landed. Safe to fail and retry", and it
could never run. A charge PayU never received would have sat `pending` forever,
re-queried on every tick, never retried, and that cycle never collected.

**Two — the amount has a different name on each surface.** The checkout response
and the webhook send `amount`; `verify_payment` sends `amt` and
`transaction_amount` and **no `amount` at all**. `_amount_paise` knew only
`amount`, so every reconciler settlement returned None and the caller fell back
to the figure we EXPECTED — recording our own hope rather than what PayU moved.
For a money ledger that is precisely the wrong way to be wrong.

⚠️ And `net_amount_debit`, which sounds like the most truthful field, is
deliberately **not** trusted first: it reads `"0.00"` on a FAILED transaction, so
preferring it would record a successful-looking ₹0 charge the moment the two
disagreed.

⚠️ **A THIRD BUG CAME OUT OF DRIVING THE CHAIN RATHER THAN THE PASSES.**
`tests/billing/test_lifecycle.py` walks one cycle end to end — schedule →
notify → debit → captured — and it immediately raised

```
TypeError: can't subtract offset-naive and offset-aware datetimes
```

from `may_debit(charge.predebit_sent_at)`. `DateTime(timezone=True)` describes
the COLUMN, not what the driver returns: asyncpg hands back aware datetimes and
SQLite naive ones. `app/core/db.py:as_utc` exists because this had already
landed three times; this was the fourth, and the worst-shaped of them —
`_debit_due` would have thrown on EVERY tick the moment any charge reached
`notified`, so **no recurring debit would ever have been collected** and the
only symptom would have been a loop logging an exception every fifteen minutes.

⚠️ **AND THE CHAIN TEST THEN CAUGHT ITSELF BEING A CLOCK TEST.** It passed,
then failed twenty minutes later at 17:11 IST — because the runner had
correctly DEFERRED a UPI debit inside NPCI's evening window (17:00–21:30) and
the test read that as a broken chain. The production code was right; the test
was flaky for whoever ran the suite at the wrong hour. It now controls the
clock, and the deferral it accidentally demonstrated is asserted deliberately:
deferred not failed, no `past_due`, cards unaffected, and the cycle still
collected once the window closes.

⚠️ **NO SINGLE-PASS TEST COULD HAVE FOUND IT.** Every other billing test
exercises one pass; the passes hand rows to each other through STATUS, and this
failure lives only where one pass reads a timestamp another pass wrote and the
database round-tripped. Chains need a chain test.

Both real replies are pinned as fixtures — in `tests/billing/test_payu_hash.py`
for the parser and `tests/billing/test_billing_events.py` for the state machine,
which now runs PayU's own words end to end and asserts the restaurant stays
shut. The live payload also confirmed three mappings that were guesses:
`payment_source: "sist"` marks a consent transaction, `mode: "UPI"` maps to the
instrument, and `error_Message` / `field9` carry the reason.

⚠️ **This is the argument for probing a sandbox rather than trusting a schema.**
The bug was not in the cryptography, which is the part everyone checks — it was
in believing an absent thing would be absent.

### Still open

* ⚠️ **Does a `si=1` consent transaction actually debit `amount`**, or is it a
  zero-value authorisation on some instruments? The checkout page says ₹7,500 is
  payable now and `verify_payment` booked the attempt at `amt: "7500.00"`, so
  the answer is almost certainly yes — but `net_amount_debit` is the field that
  settles it and it only carries a figure on a SUCCESSFUL transaction, which
  needs a card entered on PayU's page. The code assumes the first month is collected at
  consent and `paymentStartDate` is one cycle out — a 12-month plan is 1 consent
  charge + 11 debits. `schedule.payment_start_date` is one function precisely so
  shifting the whole schedule back a cycle is one line. **Settle this before the
  first real restaurant**, because getting it wrong means either a free first
  month or a double charge.
* `invoiceDisplayNumber` is minted fresh per attempt; PayU support should
  confirm a retry may carry a new one.
* **What happens at term end** — renew, re-sign, or lapse — is undecided, so
  `next_debit_on` is set to NULL and nothing auto-renews.

⚠️ The OAuth `client_id` / `client_secret` PayU issued alongside the key are
**not used by any of this**. They authenticate PayU's newer REST surface and the
Zion subscription platform; §124 is built on the classic surface — `_payment`
plus `postservice.php` — which carries a per-call hash and no bearer token. They
are parked in `.env.dev` with a comment saying nothing reads them.

### Deliberately not done

* **The delivery wallet stays on Razorpay** (`app/wallet/razorpay.py`), equally
  un-live. Two gateways, one dormant, is the stated cost of scoping this to
  subscriptions. The wallet should follow.
* **No tax invoice for a subscription.** NOKVO has no GSTIN. ⚠️
  `subscription_charges.invoice_display_number` is a PayU and bank reference and
  **must never be surfaced to a restaurant as a tax invoice number** — the day a
  GSTIN arrives, `app/invoicing/numbering.py`'s savepoint-retry loop is what a
  gap-free series wants, not this column.

### Verified

```
alembic heads
c58d3f0a6b17 (head)
```

```
3389 passed, 4 failed, 22 skipped
```

`tests/billing/` is 200 of those, across eight files, plus `test_payu_checkout.py`
and `test_abandoned_reaper.py` on the API side. The hash vectors are computed by
hand rather than by calling the function under test, because a test asserting
`request_hash(x) == request_hash(x)` passes with every pipe count.

⚠️ Four failures in `tests/delivery/test_registry.py` predate this work and are
not a regression — confirmed by running them against a stashed clean tree. They
need `WHATSAPP_CREDENTIALS_KEY`, and the cause is worth writing down because it
is a trap of the same family as §2:

**`backend/.env` is not read by anything.** `app/core/config.py` defaults
`ENV_FILE` to `.env.dev`, nothing in the repo sets `ENV_FILE`, and until §124
no `.env.dev` existed — so a file full of correct local credentials sat beside
the application being ignored, and the only symptom was four tests failing for a
reason that looked like a missing secret rather than a missing FILE. Either
rename it, copy the keys across, or run with `ENV_FILE=.env`.

### The preflight, and what it found on the live account

`python -m app.billing.preflight` makes ONE read-only `verify_payment` call for
a txnid that cannot exist, and reports whether this deployment could bill
anybody. ⚠️ **It cannot move money, so it is safe against a production account
and safe in a deploy step** — which is the point, because the thing most worth
testing from the production server is whether the production server can reach
PayU at all. `--check` exits non-zero for a gate.

⚠️ **RUN AGAINST THE LIVE CREDENTIALS ON 2026-09-13, IT FAILED:**

```
  probing https://info.payu.in/merchant/postservice.php?form=2 (read-only) …
  ✗ PayU said: Invalid Hash.
```

The identical command against the test pair passed in the same session, so the
code is not the variable. `Invalid Hash.` is PayU's answer to **four different
problems** and names none of them, which is why the command ranks them: the key
is paired with a different SALT VERSION (PayU issues v1 and v2 per key and only
one signs the classic postservice commands), the key and salt are from
different accounts, or the merchant account is not activated yet.

⚠️ **IT IS NOT AN IP-ALLOWLISTING PROBLEM, AND THE COMMAND SAYS SO EXPLICITLY.**
Allowlisting times out; it does not reject a hash. Without that line the first
move is a ticket to PayU and a two-day wait on the wrong question.

**So subscription billing cannot go live until PayU confirms which salt pairs
with key `8rYB4R` for the classic API.** Everything else is built and tested.

### Operational

```
# Before a deploy that sells anything:
#   PAYU_KEY, PAYU_SALT, PAYU_MODE=live, PAYU_CALLBACK_TOKEN, PUBLIC_BASE_URL
# All four, or every onboarding stops at the pay step.

python -c "import secrets; print(secrets.token_urlsafe(32))"   # PAYU_CALLBACK_TOKEN

# Register BOTH URLs with PayU — the webhook and the checkout return:
#   POST {PUBLIC_BASE_URL}/api/webhooks/billing/payu/{PAYU_CALLBACK_TOKEN}
#   POST {PUBLIC_BASE_URL}/api/webhooks/billing/payu/return/{PAYU_CALLBACK_TOKEN}

# Is billing wired up on THIS deployment? Read-only, safe in production.
python -m app.billing.preflight
python -m app.billing.preflight --check   # non-zero for a deploy gate

# Drive one reconciler tick by hand, without the loop:
python -c "
import asyncio
from app.core.db import SessionLocal
from app.billing.reconciler import BillingReconciler
print(asyncio.run(BillingReconciler(SessionLocal).drain_once()))
"
```


---

## 125. Voice notes, and the BSP that is no longer in the path (2026-09-14)

The voice pipeline was written in [§100](#100-reviewing-the-ordering-work-and-two-rules-it-broke-2026-09-09) and merged switched off. Nothing about it had
ever been configured — not in `backend/.env`, not in any of the three templates,
not in `infra/secrets.map` — so a diner's voice note reached
`webhooks.py`'s *"ignoring unsupported message type"* and got silence back. And
the one branch of it that had never been exercised was gated behind a provider
NOKVO no longer uses. Both are settled here.

### The provider defaults still said Gupshup

The status line at the top of this file has recorded App Review as **APPROVED**
since 2026-08-26. Every number is Meta Cloud. Two defaults had not been told:
`settings.whatsapp_provider_default` and the `WhatsAppAccount.provider` column.

⚠️ **THE SETTING IS READ BY NOTHING.** `whatsapp_provider_default` appears in
`config.py` and in no other file. The value that decides a new connection is the
COLUMN default, and `onboarding/service.py` passes `meta_cloud` explicitly on
the only path that creates a row — so today neither default changes an outcome.
That is precisely why the column one was worth flipping: the next creation site
inherits it without saying so, and the next person to set the setting will
believe they moved something. Both now say `meta_cloud`, and the setting says in
a comment that it is inert.

⚠️ **NEITHER MOVES A TENANT THAT IS ALREADY CONNECTED.** There is no
`server_default` on the column, so this is an ORM default for new inserts only.
The live provider for an existing restaurant is its own row — that is what makes
a cutover restaurant-by-restaurant rather than a flag day, and no setting may
overrule it.

**The Gupshup code stays.** The 2026-08-21 decision called it *"a seam to be
crossed, not an integration to be ripped out"*, and crossing it does not change
that. What changes is that blank `GUPSHUP_*` credentials in
`.env.prod.example` are now annotated as the CORRECT production state rather
than reading like an unfinished job.

The consequence for voice is that the weakest part of `chat/voice.py` is on a
branch no tenant reaches. The Gupshup media download has no test, has never run
against a live app, and — unlike `gupshup.py`'s send path — does not refresh an
expired app token on a 401. `voice_gupshup_enabled` stays `false`, and there is
now nothing for it to serve.

### What it took to turn voice on

Four settings, and the first two are a pair:

```
INBOUND_QUEUE_ENABLED=true
VOICE_ORDERING_ENABLED=true
DEEPGRAM_API_KEY=...            # console.deepgram.com; backend/.env only
DEEPGRAM_LANGUAGE=multi
```

⚠️ **`INBOUND_QUEUE_ENABLED` IS AN ARCHITECTURE SWITCH, NOT A FEATURE FLAG.** It
moves EVERY inbound message off FastAPI background tasks and onto the
`inbound_messages` table. Voice cannot work without it — transcription takes
seconds and can fail, and a background task has nowhere to put either fact — and
`InboxWorker.start` RAISES on voice without the queue rather than booting
half-configured and dropping voice notes quietly. It also needs
`WHATSAPP_CREDENTIALS_KEY` (`crypto.configured()`, or the worker refuses) and
migration `d98b51c703a2`, which `scripts/deploy.sh` applies on every deploy.

⚠️ **`ORDERING_PILOT_RESTAURANT_IDS` EMPTY MEANS EVERY RESTAURANT, NOT NONE.**
Same for every `ordering_*` flag it scopes. Set it before the switches, not
after.

### ⚠️ `multi` and `te` are exclusive, and Telugu is not in `multi`

`deepgram_language` is typed `Literal["multi", "te"]`, which §100 already noted
is the real Nova-3 constraint. What that constraint COSTS was never written
down. Nova-3's multilingual code-switching covers English, Spanish, French,
German, Hindi, Russian, Portuguese, Japanese, Italian and Dutch. **Telugu is not
among them.** It exists on Nova-3 only as the monolingual `te`, which then does
not code-switch with English.

`multi` is the default because a Hyderabad diner mixing English into Hindi is
the ordinary case and `te` would mishear every one of them. The setting is
deployment-wide, so this is a decision about every restaurant on the platform
rather than about the pilot — worth knowing before someone flips it for one.

### ⚠️ The file the configuration went into first was one nothing reads

`backend/.env` and `backend/.env.dev` sit beside each other, and only the second
is loaded — `config.py` defaults `ENV_FILE` to `.env.dev`, which is the split
`a178b4f` made deliberately so that *"a file named `.env.dev` sitting next to a
`DATABASE_URL` pointing at production reads as wrong at a glance"*. The older
`.env` still carries a full set of values and a header telling you to `source`
it, so it looks live. Settings written into it are simply not read, and the
symptom is silence rather than an error.

It had already cost something before today: `whatsapp_credentials_key` lives in
that stale file, so locally `crypto.configured()` was False and four
`tests/delivery/test_registry.py` tests failed for want of it. `.env.dev` now
carries the key, and those four pass. **The whole local suite is green:
3,395 passed, 21 skipped.**

### ⚠️ Three transport tests were reading the ambient flag

`tests/channels/test_webhooks.py` is about the door — path tokens, signatures,
and the ack that must go out regardless. Its `captured` fixture stubs
`handle_inbound`, which is `_queue_or_background`'s BACKGROUND branch, and
nothing pinned the setting that chooses between them. So turning the queue on
sent those payloads to the durable table, the route answered 503 from a
database this suite deliberately does not have, and three authentication tests
went red for a reason that has nothing to do with authentication.

The fixture pins the branch it is the fixture for, and
`test_the_queue_branch_still_acks` covers the other one — because on either
branch, a missing 200 means Meta retries a message that did arrive.

### Three things that were assumed, and are now checked

**mutagen parses what WhatsApp actually sends.** `test_voice_inbox.py` builds
its fixtures with `wave.open` — every test feeds `validate_audio` a WAV, and
WhatsApp only ever sends `audio/ogg; codecs=opus`. So the format the product
receives had never once been through the function that gates it. Checked with a
hand-built Ogg Opus stream: sniffed as `OggOpus`, duration 2.0s, `validate_audio`
returns it. It works — but it was a guess until today, and a WAV-only fixture
is why.

**Keyterm prompting survives `language=multi`.** Deepgram supports keyterms on
Nova-3 multilingual, capped at 500 tokens across all of them; `voice.py` budgets
400 BYTES, comfortably under.

**And the whole path was run once, for real.** A synthesised utterance — *"two
butter naan and one chicken 65 please"* — through `voice.transcribe` with only
the WhatsApp media download stubbed, against the live key, came back:

```
'Two Butter Naan and one Chicken 65, please.'
```

⚠️ **THE CAPITALISATION IS THE EVIDENCE.** `Butter Naan` and `Chicken 65` are
returned spelled as the keyterms were passed, which is what proves the menu
names reached the model rather than merely being accepted by it. Key, params,
confidence floor and keyterm budget are all confirmed working together — not
just configured.

### ⚠️ A blank boolean in a template is not "off", it is a boot failure

`test_repo_hygiene` requires tracked templates to carry no values — the property
that makes the `.gitignore` negations safe. The obvious way to satisfy it was to
ship `INBOUND_QUEUE_ENABLED=` blank.

pydantic reads that as the empty string and raises `bool_parsing`. A template
blanked to pass the test would hand somebody a file that refuses to start, which
is how `DEBUG` and `COOKIE_SECURE` came to be on `CONFIG_NOT_CREDENTIAL` in the
first place. The two switches, the language and the pilot list are named there
now, with `false` shipped visibly — the same argument `PAYU_MODE` is there on.

⚠️ `DEEPGRAM_API_KEY` is deliberately NOT on that list. It is the credential;
it stays blank in all three templates and lives in `backend/.env` and Key Vault.
`infra/secrets.map` needs no edit — `--sync-new` discovers it and creates
`deepgram-api-key` from the host file.

### Not done

* **Nothing caps what Deepgram may spend.** `app/core/limits.py` bounds a day's
  LLM bill by summing `llm_calls` — *"only a spend cap bounds a bill"* — and
  voice is a second metered vendor with no counter, no daily ceiling and no
  per-diner cap. A hundred voice notes is a hundred billable requests, and the
  first place it would show up is an invoice.
* **`needs_review` has no operator surface.** The string appears in
  `messaging/inbox.py` and nowhere else: no console page, no endpoint, no
  metric, no alert. The durable queue's parking lot is invisible, which is
  §99's *"105 inbound messages were `ignored` in 24 hours… nothing alerting
  anyone"* in a new shape. Nor is there a counter for voice refusals.
* **Transcription blocks every other conversation.** `drain_once` walks
  partitions serially in one loop and `transcribe` holds `asyncio.timeout(50)`,
  so one slow voice note delays the next message in every other conversation.
  The background-task path it replaces was concurrent — this is a latency
  regression for diners who never sent a voice note.
* **The diner is never told what was heard.** `inbox.py` stamps
  `"_source": "voice"` on the synthesised text message and NOTHING READS IT —
  backend or frontend. A misheard dish enters the cart with no confirmation, and
  `mark_read` only fires after transcription, so for those seconds there is not
  even a tick.
* **The privacy notice does not mention it.** `legal/customer-privacy/v1.md`
  names Google Maps Platform as the only third party that receives diner data.
  Voice sends the recording itself to Deepgram, in the US. Under DPDP that
  belongs in the notice BEFORE the first voice note from a real diner — a v2,
  not an edit.


---

## 126. The voice tracker, and the three numbers that did not exist (2026-09-14)

[§125](#125-voice-notes-and-the-bsp-that-is-no-longer-in-the-path-2026-09-14)
turned voice ordering on and listed five things still missing. Two of them were
the same missing thing: **nobody could see what voice was doing.** There was no
spend accounting, and `needs_review` — the durable queue's parking lot — existed
only as a string in `messaging/inbox.py`. The UltraAdmin panel has a **Voice**
tab now, beside Messages, and it reads both.

### ⚠️ A FINISHED VOICE NOTE LEFT NO EVIDENCE IT HAD EVER BEEN ONE

This is the part that had to be built before anything could be counted.

`_process` rewrites an audio message into a TEXT message the moment it is
transcribed — that is the whole design, and it is why the existing pipeline
needed no changes to accept speech. `_finish` then erases
`payload_encrypted`, which is what lets erasure and deduplication co-exist on
one row.

Between them, a successful voice note ends as a row that is byte-for-byte
indistinguishable from a typed one. A REFUSED note leaves `error` behind, so a
tracker built on what already existed could have counted **failures and nothing
else** — the most misleading page it is possible to build, because every number
on it would have been real.

Three nullable columns (`f2a7c41d9b06`) fix it, and all three are METADATA
rather than content, so they outlive the payload without outliving the diner's
privacy:

| column | why it cannot be derived |
|---|---|
| `kind` | the provider's own `type` at enqueue. Stamped before `_process` can rewrite it. |
| `audio_seconds` | `validate_audio` always measured it and threw it away. Deepgram bills by the minute. |
| `completed_at` | queue lag, for every kind — `drain_once` walks partitions serially, so one slow transcription is felt by every other conversation. |

⚠️ **`kind IS NULL` MEANS "ENQUEUED BEFORE THIS MIGRATION", NOT "NOT A VOICE
NOTE".** The endpoint filters on `kind = 'audio'` rather than on `kind != 'text'`
for exactly that reason. A window reaching back past this deploy under-counts,
which is honest; the alternative reads as a confident number and is wrong.

### ⚠️ `error` is why a row ENDED, not a log of its attempts

Found while writing the query, not while writing the code. A retryable
`provider_unavailable` sets `row.error` and re-queues; if the retry then
succeeded, the error stayed on the finished row. Nothing read it, so nothing was
broken — until a tracker that reads a non-null error as a refusal would have
counted **a voice note that worked as one that failed.**

`_process` clears it on the success path now, and
`test_a_retryable_failure_that_later_succeeds_is_not_a_refusal` pins it. The
failure mode is worth naming: a latent inconsistency is harmless right up until
something starts reading it, and then it is a wrong number on a page built to be
trusted.

### `_finish`, because five places end a row

`completed_at` had to be set at every terminal state. There were five, and a
stamp missing from any one of them would not fail — it would quietly make the
lag number a lie. One function sets status, erases the payload and stamps, the
same discipline `onboarding/service.py:_repair_blocked` already applies to its
own closed set of reasons.

### The queue panel is wider than the tab it sits on

`needs_review` and `pending` are **not windowed**, and are counted across every
message kind rather than only audio. Two reasons, and the second is the real
one:

* A row parked three weeks ago is still parked. Hiding it because the reader
  picked "last 7 days" is how it stayed invisible.
* **Turning voice on is what put every inbound message on that queue.** Voice
  requires `INBOUND_QUEUE_ENABLED`; the parking lot is the price of the feature,
  so surfacing it for audio alone would be perverse.

§99's outstanding item — *"105 inbound messages were `ignored` in 24 hours…
nothing telling the diner and nothing alerting anyone"* — is the failure this
panel exists to make impossible to miss. It is still not an ALERT, and that
remains outstanding; it is now at least a number somebody can see.

### ⚠️ Zero has two meanings, so the page says which

`enabled` and `configured` are returned beside the counts. "No voice notes this
week" reads as a quiet week or as a broken feature depending entirely on two
env vars, and an operator should never have to open `/opt/nokvo/.env.prod` to
find out which one they are looking at.

### ⚠️ A shared CSS class needs a shared definition

`viz-fill-*` is built by interpolation — `` `viz-fill-${slot}` `` — so Tailwind
cannot see those class names and does not generate them. The only thing that
made them exist was a `<style>` block **inside `MessageTracker`**.

So the second chart to use the palette would have rendered with no fill at all
whenever the Messages tab was not the one on screen. Found by looking for the
rule rather than by seeing it break, which is the only way this one gets found
before a reader reports "the chart is blank". It is
`components/charts/Palette.tsx` now, imported by both.

### A median in Python, not `percentile_cont` in SQL

The suite runs on SQLite, which has no ordered-set aggregate. A number computed
only in production is a number nobody can test, so the lag median is sorted in
the process — bounded by the window and by `completed_at IS NOT NULL`. Same
reasoning that makes every other query here use `func.date` rather than
`date_trunc`.

### Not done

* **Still no ceiling on Deepgram spend.** The tab makes the minutes VISIBLE; it
  does not bound them. `app/core/limits.py` is the shape the answer should take
  — a cap that reads the accounting rather than a second tally.
* **Still no alert.** `needs_review > 0` is red on a page somebody has to open.
  `deploy/prometheus/alerts.yml` is where it stops being something to remember
  to look at.
* **The tab under-counts anything enqueued before `f2a7c41d9b06`**, by design.
  It fills in from this deploy forward.


---

## 127. Marketing, phase one: the permission before the product (2026-09-14)

`frontend/app/(console)/marketing/page.tsx` has said "Blocked on App Review"
since 2026-08-17 and listed four blockers. The first cleared on 2026-08-26
([§125](#125-voice-notes-and-the-bsp-that-is-no-longer-in-the-path-2026-09-14)).
This is the third one — *"an opt-in audience: STOP is already honoured, and
marketing sends must respect it"* — and the first half of that sentence was
**not true**.

The plan is a restaurant composing a message, picking a segment of its own
diners, paying **₹1.50 per recipient** up front, and sending. None of that is
in this section. What is here is the part that has to exist before any of it is
lawful, and two findings made that ordering non-negotiable.

### ⚠️ There was no opt-out. At all.

`NotificationStatus.skipped_opted_out` has been declared in
`app/models/notification.py` since the notifier was written, and it is **set
nowhere**. `notifier.py`'s own docstring says *"`STOP` is checked by `agent.py`
on the inbound path"* — and `agent.py` is the stdlib App Review demo, not the
production path. Grepping the FastAPI backend for a STOP handler returns
nothing but stopwords.

So the status existed, the docstring asserted the behaviour, and no diner who
typed STOP had ever been listened to. Nothing was broken by it, because nothing
marketing existed to stop — which is exactly how a gap like this survives.

`navigation.looks_like_opt_out` and a branch in `handle_inbound` now do it,
placed **above the address gate** beside the FORGET ME check. Not by analogy —
§99 records the identical bug for FORGET ME, where "forget me" was nine
characters, fell under `MIN_ADDRESS`, and came back as *"that doesn't look like
an address"*. "stop" is four. Putting it anywhere else would have been
repeating a known bug knowingly.

### ⚠️ And order history is not consent

The only consent in the schema is `Diner.taste_sharing_consent_at`, which is
cross-restaurant taste sharing. `customer-privacy/v1.md` §3 lists seven lawful
bases and marketing is not among them. **On day one the consented audience is
zero**, however many orders a restaurant has.

`diner_marketing_consent` is new, and the two design decisions worth recording:

**It is tenant-scoped, and deliberately NOT a column on `diners`.** That
table's docstring is explicit — it is the one table with no `restaurant_id`,
and *"nothing tenant-owned lands in this table"*. Agreeing to hear from your
regular biryani place is not agreeing to hear from every restaurant on the
platform, and a column there would have made it exactly that.

**`opted_out_at` is terminal and survives erasure.** A suppression record that
can be deleted suppresses nothing: delete it, and the next audience query reads
"no row" as "never asked" and messages somebody who told us to stop. So
`taste/consent.py:forget` **revokes rather than deletes**, and what survives a
FORGET ME is a phone id and a timestamp — the least that can be kept while
still keeping the promise. That is a deliberate exception to §26's *"a hard
delete, not a flag"*, and it is the only one.

### ⚠️ Three ways a tick could have become a loophole

Each of these is a test, because each was reachable:

* **A checkout tick could undo a STOP.** Put the box in front of the same diner
  on their next order and they are back on the list. `grant` refuses anyone who
  has opted out.
* **The refusal had to be GLOBAL, not per-row.** A diner who opted out and then
  orders from a restaurant they have never used has no row for that pair — so a
  per-restaurant check finds nothing, reads "never asked", and consents them.
  The suppression would have failed for precisely the restaurants that had not
  met them yet. `grant` calls `opted_out_anywhere`, and it does so **inside the
  function** rather than asking every caller to remember: a convention decays,
  a chokepoint does not.
* **A pre-emptive STOP recorded nothing.** An `UPDATE` touching zero rows is
  not a record. Somebody can type STOP before a single restaurant has asked
  them, and without a row written there is nothing for `opted_out_anywhere` to
  find — the opt-out would have lasted exactly until the first restaurant asked.

### The third tick, and the one that is never seeded

The cart Flow now carries `promos` beside `terms` and `taste`. Three ticks
because they are three permissions, which is what DPDP means by unbundled.

⚠️ **It is the only box on the form with no `init-values` entry, and that is the
point.** Seeding exists so a continuous permission is not silently revoked by
somebody who did not notice the box. Marketing consent is granted by an
affirmative action *each time*, so a pre-ticked box would be the opposite of
the thing it records. `terms` is left out for the mirror-image reason.

⚠️ **And an UNTICKED box still marks `asked_at`.** A diner who looked at the box
and moved on has made up their mind; the one-time in-window question is for
diners who ordered before the box existed. Without this, everyone who ignored
the tick would get nagged in the chat afterwards.

### Privacy policy v2

`customer-privacy/v2.md` adds a purposes row, a full section 6 on how
promotions start and stop, and — outstanding since §125 — **Deepgram as a
processor**, with voice recordings recorded in the retention table as *"not
kept at all"*.

v1.md stays on disk. A diner who consented under v1 agreed to what v1 said, and
a policy whose earlier versions are deleted cannot evidence that.

### Two guard tests earned their keep

`test_the_cascade_lists_match_the_actual_schema` failed the moment the table
landed: a new `ON DELETE CASCADE` off `restaurants` that `_tally` did not count
means the delete route under-reports what it is about to destroy. And
`tests/taste/` failed because `forget` now touches a table its schema did not
build — which is the correct signal that erasure gained a dependency.

### Not done

* **Nothing calls `ask_payload` yet.** The one-time in-window question renders
  and its buttons work; what is not decided is WHEN to put it. After an order
  completes is the obvious moment and also the most intrusive, and the answer
  changes how the bootstrap population is reached. It is a product call, not a
  code gap.
* **Phase 2** — the three per-WABA marketing templates (Meta reviews these by
  hand, so it is the long pole) and the segment queries.
* **Phase 3** — campaigns, the one-off PayU checkout, and the send loop.
  ⚠️ `payu.checkout_params` cannot be reused: it hardcodes `si=1` and folds
  `si_details` into the hash, so it registers a mandate rather than taking a
  one-off payment.


---

## 128. Marketing, phase two: three shapes and one WHERE clause (2026-09-14)

[§127](#127-marketing-phase-one-the-permission-before-the-product-2026-09-14)
built the permission. This builds the two things a campaign needs before it can
be priced: **something approvable to send**, and **a defensible answer to who
it goes to**.

### ⚠️ The owner does not write the template. They write a variable.

`app/onboarding/meta.py` already records the asymmetry: *"authentication
templates built from the fixed shape below carry no free text to review and
come back APPROVED without a human in the loop."* Marketing is the other side
of that sentence. Every one goes to a reviewer, hours to days, and a rejection
is a campaign that cannot be sent until somebody writes different words and
waits again.

"The owner writes anything and we submit it" is therefore not a product. It is
a queue with multi-day latency in front of the one feature that is supposed to
be immediate.

So **three shapes are ours** — an offer, a we-miss-you, a something-new — and
they are approved once per WABA at go-live. What the owner writes goes into a
variable, which needs no re-approval. That is the whole trade.

⚠️ **EVERY SHAPE HAS THE SAME VARIABLE LAYOUT, AND THAT IS NOT TIDINESS.**
`{{1}}` is the diner's name, `{{2}}` the restaurant's, `{{3}}` the owner's line,
on all three. Meta matches parameters to placeholders **by position** and has
no idea what any of them mean — so a shape that ordered them differently would
address diners by their restaurant's name, silently, and only in production.
One layout means one order to get right, and
`test_render_and_the_send_payload_agree_on_order` pins the preview and the send
path to it together.

⚠️ **AND THE CATEGORY IS STATED RATHER THAN LEFT TO META.** A template
submitted without one is categorised by the reviewer, and
`app/models/message_usage.py` is emphatic that the category which gets BILLED
is the one it was APPROVED under. Saying `MARKETING` out loud means the price
quoted and the price charged were decided by the same word.

### ⚠️ "Submitted" and "sendable" are different facts

`marketing_templates` is a **cache of Meta's answer, not the answer**. Two
consequences that the tests pin:

* The normal outcome of submission is `PENDING`. A console that reported
  success on submission would have an owner composing a campaign they cannot
  send; a `sendable` check that trusted a row's existence would fail at the
  last step — *after payment*.
* **An APPROVED template can stop being APPROVED.** Meta pauses one whose
  recipients report it and disables one that keeps being reported, and it does
  not tell us when it happens. The first signal is a failed send. So the status
  is polled before a campaign is quoted rather than written once and trusted.

### Consent is a WHERE clause

`app/models/taste.py` states the rule for the taste graph — *"that is what lets
the read path enforce consent as a WHERE clause instead of as a rule someone
has to remember"* — and `audience.py` is the same rule with more at stake.

There is exactly **one** function that produces recipients. Every segment is a
narrowing of it, and the consent join is in the base query rather than in each
branch. A second path that assembled diners and then removed the unconsented
ones would work perfectly and be one refactor away from not working at all.

⚠️ **The count and the list come from the same query.** One is what a
restaurant is charged; the other is who gets messaged. Two queries that could
disagree is two queries that eventually will, and the gap is somebody paying
for a message nobody received.

Three exclusions that are easy to miss and each now a test:

* **`is_demo` orders are not customers.** Those rows exist so a restaurant can
  rehearse. Messaging the numbers used to rehearse is at best embarrassing and
  at worst a charge for texting a NOKVO staff member's phone.
* **A blank dish matches NOBODY, not everybody.** An empty field on a targeted
  campaign must not quietly widen it into a blast the restaurant then pays for.
* **`COUNTED`, never a literal tuple of statuses.** §27's lesson: a hand-written
  tuple silently dropped every order that was actually in the kitchen.

### ⚠️ Every restaurant that is already live would have got nothing

Templates are submitted in `activate()`, which has already run for every tenant
currently connected. Without a second route the pilot restaurant would have a
Marketing page that could never send anything and no way to find out why —
exactly the gap `flows repair` exists for, and the same answer:
`python -m app.marketing.provision [restaurant_id]`, wired into `repair.yml` as
a `templates` task.

It exits non-zero when anything is not APPROVED, so it reads as a pilot
checklist rather than as a log to skim. ⚠️ It is in `repair.yml` rather than
`diagnose.yml` because the FIRST run submits — re-running is a read, but a
write belongs where writes are expected.

### Not done

* **Nothing sends yet.** Phase 3 is campaigns, the one-off PayU checkout and
  the send loop. ⚠️ `payu.checkout_params` still cannot be reused: it hardcodes
  `si=1` and folds `si_details` into the hash, so it registers a mandate rather
  than taking a payment.
* **The templates have not been submitted to Meta once.** Everything above is
  tested against a stubbed Graph. The long pole is a real reviewer looking at
  real words, and it should be started before any of Phase 3 is written — run
  the `templates` repair task against restaurant 1 and watch what comes back.


---

## 129. Marketing, phase three: pay for it, then send it (2026-09-14)

[§127](#127-marketing-phase-one-the-permission-before-the-product-2026-09-14)
built the permission, [§128](#128-marketing-phase-two-three-shapes-and-one-where-clause-2026-09-14)
built the templates and the audience. This connects them to money and to
WhatsApp, and the `EmptyState` that had been on `/marketing` since 2026-08-17
is gone.

### The price is a rate card, not a constant

| | paise |
|---|---|
| Meta India marketing rate | 86.31 |
| + 18% GST (NOKVO has no GSTIN — not reclaimable) | **101.85** |
| NOKVO charges | **150.00** |
| Margin | 48.15 (**32%**) |

⚠️ **AND A QUOTE BELOW COST IS REFUSED RATHER THAN DISCOUNTED.** That rate has
already moved once, from 78.46 to 86.31 — about 10% — in a single step. A sale
price living as a constant would have kept selling at the old margin right
through the rise, and the first sign would have been an invoice. Both numbers
are settings, `pricing.quote` reads both on **every** quote rather than once at
boot, and selling under the floor is refused: that is not a promotion, it is
paying diners' message costs on a restaurant's behalf, at a volume the
restaurant chooses.

### ⚠️ The audience is frozen when payment starts

`audience.count()` moves — somebody opts out, a new diner ticks the box, an
order ages past a segment boundary. A campaign that priced off a live count and
then sent to a live count would **charge one number and send another**, and
nobody could say afterwards which was right.

So `campaign_recipients` is written before the payment page opens, and it is
the bill and the send list at once. `recipients_quoted` is
`COUNT(campaign_recipients)` by construction.

⚠️ **BUT THE FREEZE IS A PRICE, NOT A PERMISSION.** A diner who replies STOP
between payment and send is still skipped — consent beats the snapshot, always,
and `sender.py` re-checks every recipient at the last possible moment. The
money does not buy back a withdrawn consent.
`test_consent_withdrawn_after_payment_still_wins` is the most important test in
the feature.

What is not spent becomes **credit**, applied to the restaurant's next
campaign. That avoids building a refund rail for amounts that are usually
single-digit rupees — and the credit is calculated at the **snapshotted** price,
not today's, or a rate rise would quietly hand restaurants more than they paid.

### ⚠️ `checkout_params` registers a twelve-month mandate

The existing PayU builder hardcodes `"si": "1"` and folds `si_details` into the
hash. A restaurant buying one campaign has agreed to none of that, and §124
already warns about a gateway that *"can charge a real card and register a real
twelve-month mandate against a real owner"*.

`oneoff_checkout_params` is the sibling: the same chain **minus `si_details`**,
and nothing else. The six pipes after `udf5` are still the five reserved
`udf6`–`udf10` slots and still have to be there — dropping them along with the
details is the mistake that looks right and fails with a refusal that does not
say why.

⚠️ **The hand-written vector caught a miscount on its first run — mine, in the
test, not the code's.** That is the outcome a vector is for either way: a chain
built the way the code builds it agrees with the code by construction and proves
nothing.

### One endpoint, two products, one prefix

`nk…` is a subscription, `mk…` is a campaign, and `apply_response` routes on
that before it queries anything. Not tidiness: the subscription path runs
`_apply_consent`, **which registers the mandate**. Telling them apart by
querying both tables and hoping only one matched would have left the failure
mode as "a campaign payment registers a standing instruction".

⚠️ Only `success` marks a campaign paid. PayU reports `failure` and `pending`
on the same endpoint, and a campaign that went out on a pending payment is a
campaign NOKVO funded.

### The send loop, and the four rules that are not about throughput

`Notification` could not be reused and it is not a near miss: `order_code` is
required, `event_key` derives from an order transition, and `Notifier` **refuses
anything outside Meta's 24-hour window** — which is exactly what a marketing
template exists to escape. Bending it would have meant making that window check
conditional, and that check is what stands between this product and a policy
violation. The *pattern* is reused; it is the fourth loop of this shape.

1. **Consent re-checked per recipient at send time.** The snapshot is a price.
2. **`bot_enabled` PAUSES rather than skips.** An owner who turned the bot off
   has taken their WhatsApp back, and a campaign talking over them is what that
   switch exists to stop. The messages stay `pending` — they are paid for and
   nobody asked for a refund — and resume when the switch comes back.
3. **A refused send is credited, never retried.** A template refusal will still
   be true in five minutes; retrying spends the restaurant's money on the same
   refusal.
4. **A per-diner weekly cap.** ⚠️ The WABA's quality rating is not one
   campaign's to spend: too many promotions and diners block the number, enough
   blocks downgrade the messaging tier, and that tier is shared with ordering,
   sign-in codes and order updates. One restaurant's enthusiasm would be paid
   for by every diner on the platform.

### Two empty states, because they are not the same empty

"Meta has not approved your templates yet" is something to **wait** for.
"Nobody has opted in yet" is something to **understand** — consent is collected
at checkout and the list fills as diners order. A single "nothing here" would
send an owner to support for the wrong one.

The console also shows sent, skipped and credited as three numbers rather than
one. *"You paid for 415 and 412 arrived"* is the question the page exists to
answer before anybody asks it, and the answer is usually "three replied STOP
after you paid, so they were skipped and you were credited".

### Not done

* **Nothing has been sent to a real diner.** Everything is tested against a
  stubbed Graph and a stubbed gateway. The pilot run is: submit the templates
  (`repair.yml` → `templates`), wait for Meta, opt two controlled numbers in
  through checkout, then a campaign of two on `PAYU_MODE=test`.
* **`ask_payload` still has no trigger** — §127's open product call. The
  existing customer base cannot be reached until somebody decides when to put
  the question.
* **No campaign surface in `/ultra`.** NOKVO can see what Meta billed for in
  the Messages tab, but not which campaign it belonged to.


---

## 130. Ten loopholes in a suite that was green (2026-09-14)

§127–§129 shipped marketing with 3,512 tests passing. Auditing the result
against this repository's own stated invariants found **ten defects — three of
them losing money or messaging a diner twice.** Nothing was live yet, which is
the only reason this section is about fixes rather than an incident.

The useful lesson is the cheap one: **green proves the paths somebody thought
to write.** Every defect below sat in code whose tests passed.

### ⚠️ 1. Every diner would have got the message twice

`backend/Dockerfile` runs `--workers 2` and states the invariant that makes it
safe: *"every background loop is now guarded by an advisory lock or SKIP
LOCKED"*. `CampaignSender` was guarded by **neither** — both workers would read
the same campaign, read the same pending recipients, and send.

Worse, `sender.py`'s own docstring claimed *"`FOR UPDATE SKIP LOCKED`, a
bounded batch, backoff when idle"* was the pattern being reused. It was not.
That is the kind of comment that stops the next reader checking.

Two defences now, and the second is the one that matters:

* `.with_for_update(skip_locked=True)` on both selects, as
  `messaging/notifier.py` and `taste/projector.py` already do.
* ⚠️ **A COMPARE-AND-SWAP CLAIM, BECAUSE THE ROW LOCK IS A POSTGRES FEATURE.**
  SQLAlchemy omits `SKIP LOCKED` silently on SQLite — so the lock is absent in
  the entire test suite, and a concurrency test there passes whether or not the
  clause exists. `UPDATE … SET status='sending' WHERE status='pending'` touches
  one row or zero on **every** dialect, and the rowcount is the answer. Same
  mechanism `cart/idempotency.py` uses inbound.

The test that proves the lock is a **dialect compilation check**, because it is
the only honest one available under SQLite. The test that proves the *claim* is
two senders under `asyncio.gather` — and it failed until the claim existed.

### ⚠️ 2. Cancel, then pay, and the money vanished

An owner reaches the PayU page, goes back, cancels — and then completes the
payment anyway. `mark_paid` refuses anything not `awaiting_payment`, which is
correct for idempotency and **silently swallowed a real payment**: NOKVO kept
the money, the restaurant got nothing, and no row anywhere said so.

It cannot be un-cancelled — `cancel()` deletes the frozen recipients — so the
amount is credited to the next campaign, which is the mechanism that already
exists for money paid and not spent.

### ⚠️ 3. The same credit could be spent twice

`available_credit` is `SUM(credited) - SUM(applied)`. Two campaigns frozen at
the same moment both read the balance and both apply it. `freeze` now takes
`FOR UPDATE` on the restaurant's campaign rows; the console's read path
deliberately does not.

### 4. One paused campaign stalled the entire platform

`drain_once` selected the oldest working campaign with `LIMIT 1`. A restaurant
with `bot_enabled` off returns without sending — and the next tick selected the
**same** campaign, forever. Every other restaurant's campaigns waited behind it.

Rule 2 (pause rather than skip) is right. `LIMIT 1` is what made it fatal.

### 5. A `basic_1` restaurant could send campaigns

`app/models/plan.py` sells "Marketing" from the 3-month plan upward. Nothing in
the feature read a subscription — the word did not appear. The approved plan
said to gate this and I did not.

⚠️ **AND THE FIRST FIX WAS WORSE THAN THE BUG.** Deriving the gate from
`"marketing" in plan.unlock` looked tidy and would have **refused the two most
expensive plans on the sheet**: `visibility_9` and `growth_12` both include
marketing and neither says the word in its headline. It reads `Plan.marketing`
now — a flag beside `priority`, which is the precedent for exactly this.

### ⚠️ 6. Three definitions of one consent rule

`audience.py` said it in SQL, `sender.py` said it in Python, and
`MarketingConsent.may_be_marketed_to` said it as a property **neither
enforcement path called**. Three copies of the one rule that must never drift,
with the authoritative-looking one dead.

One rule now, two dialects, side by side on the model: `allowed()` for the
audience query, `may_be_marketed_to` for the send path. The audience query
decides who is CHARGED and the sender decides who is MESSAGED, and those
disagreeing is the failure nobody notices until a diner complains.

### 7. A diner's name could fail the send

The owner's message was whitespace-normalised because Meta rejects a template
parameter containing a newline. The **diner's name** got only `.strip()` — and
a WhatsApp profile name can hold one. The send failed, was credited, and left a
reason nobody would have diagnosed.

### 8. Three Graph calls per console page load

`GET /ready` polled Meta for every template every time, on an app-level quota
shared with onboarding, sign-in templates and flow provisioning.
`MarketingTemplate.checked_at` existed precisely to avoid that and was unused.

⚠️ **THE THROTTLE EXPOSED A FALSE CLAIM IN ITS OWN FIX.** The comment said
*"`freeze` re-checks it at the moment that matters"* — and `freeze` called
`sendable()`, which is a **database read**. A template paused inside the
five-minute window would have been paid for on a cached status. `refresh` takes
a `force` now and `freeze` uses it; the comment is true.

### ⚠️ 9. The return URL dropped the guards billing wrote

`app/api/billing.py:_return_url` refuses with a 503 when `PUBLIC_BASE_URL` or
`PAYU_CALLBACK_TOKEN` is unset — *"the return endpoint would refuse the
response to a payment already taken."* The marketing copy reimplemented the
f-string and kept **neither guard**. Deleted; billing's is imported.

Two of the ten (this and §1) are the same mistake: **copying a pattern's shape
and dropping the guard that made it safe.** A pattern is not its syntax.

### 10. The page lost its title

Converting `marketing/page.tsx` to `"use client"` silently dropped
`export const metadata` — not available in a Client Component. Found by reading
`node_modules/next/dist/docs`, which this project's `AGENTS.md` points at and
which states the remedy directly: keep the page a Server Component and move the
client logic to a separate file. It is a server shell over
`components/marketing/MarketingConsole.tsx` now.

### Still open

Unchanged from §129 and none of them a loophole: `ask_payload` has no trigger,
`/ultra` has no campaign surface, and **nothing has been sent to a real diner**
— the templates have still not been in front of a Meta reviewer.


---

## 131. PayU out, Cashfree in (2026-09-14)

Every rupee this product charges — the twelve-month subscription mandate that
gates onboarding (§124), the recurring debits its reconciler collects, and the
one-off campaign payments from §129 — now goes through Cashfree.

**A clean replacement, not a dual-run.** PayU never took money: no credential
was ever in Key Vault, no mandate was ever registered. That single fact is what
made this a code change rather than a re-authorization campaign across every
subscriber — **a mandate cannot be moved between gateways**, because it is a
contract between the payer and the provider.

### The seam was already there, and this is the first withdrawal

`e41a7c9b8d35` said it in as many words twelve days ago: *"`gateway` IS A
VALUE, NOT A COLUMN NAME… Encoding it as data makes the next switch a row
change. PayU is the only value written today."*

It was right. `gateway`, `mandate_id`, `mandate_txnid`, `next_debit_on`, every
cycle counter and every paise column describe a **subscription**, not a
provider, and none of them moved. What went was four columns that were PayU's
alone.

### ⚠️ The webhook signature is the inverse of the rule that stood here

`api/billing.py` said, correctly, until today: *"the form is parsed first and
the CHAIN is what is verified. Reordering or re-encoding the body cannot change
the outcome, **because the body is not what was signed**."*

Cashfree signs `x-webhook-timestamp + THE EXACT BYTES`.

So parsing first and verifying a re-serialized payload **passes every local
test** — a dict we dumped ourselves round-trips perfectly — and **rejects every
live webhook**, because Python's separators and key order are not Cashfree's.
`await request.body()` now happens before anything touches the payload, and
`verify_webhook` takes `bytes` with no overload that takes a dict, so the
mistake cannot be written. Two tests pin it: one on the verifier, one on the
route.

⚠️ What was the structural difference from `wallet/razorpay.py:verify` is now
the thing the two agree on.

### The notify stage became Cashfree's, and the lead time did not

PayU needed `pre_debit_SI`, then `si_transaction`, at least 48 hours apart, with
us owning both calls and the gap. Cashfree takes **one** call carrying a
`payment_schedule_date` and sends the notice itself.

⚠️ **BUT ONLY BECAUSE OF THE FLOW WE PICKED.** Cashfree offers a
merchant-controlled mode where `notify-mandate` and `execute-mandate` are
separate and the 25-hour gap is ours again. Choosing the single-call flow is
what makes the notice theirs, and that is a decision, not a property of the
gateway.

So `pre_debit`, `request_id_for`, `invoice_for` and `needs_predebit` are gone —
and `SUBMIT_LEAD` still aims three days out, because their notice still has to
land before the date we name. A charge handed over 25 hours ahead would sit
exactly on their floor with no room for a retry, which is the argument PayU's
48-hour floor already made against submitting at exactly 48.

### ⚠️ Where NPCI's quiet windows survived

Under PayU the runner executed the debit, so honouring the off-peak request
meant **deferring our own call**. Cashfree executes on a date we hand over — so
if we handed over a bare date, a rule NPCI addressed to merchants would quietly
stop being honoured by this one.

`schedule_at` sends an **instant**, not a date, and picks an hour outside both
windows. The rule is NPCI's, not PayU's, and deleting the tests with the gateway
would have been the easy reading and the wrong one.

### What the migration gives back

⚠️ **`consent_form` NOW MAKES A NETWORK CALL.** PayU's hosted checkout let us
sign a form locally, so a PayU outage was a payment the owner retried rather
than an onboarding that could not proceed — and §124 recorded that as *strictly
better* than the Razorpay design before it, which needed a round trip to mint a
`short_url`. Cashfree is back to needing one.

It is reported as a 503 — a payment to retry, not a broken page — and
`consent_form` refuses before minting anything when credentials are unset, which
is the property PayU got for free and which a test caught us losing.

### One shape for the state machine, two edges that translate

There are two ways a verdict arrives — the webhook and the reconciler's poll —
and `service.apply_response` must see **one** shape from both, or there are two
sets of rules and the untested one is whichever a reader forgets. So PayU's
field names (`mihpayid`, `mode`, `error_Message`) stopped being the internal
lingua franca: `_verdict_from` and `_as_verdict` translate at the edges, and the
state machine reads `payment_id`, `instrument`, `reason`.

### Deleted, and one thing deliberately kept

Gone: `billing/payu.py` (561 lines), its hash-vector tests, the PayU checkout
tests, the `si`/`udf`/reverse-chain machinery, and `PAYU_KEY` / `PAYU_SALT` /
`PAYU_MODE`. `payu_callback_token` became `billing_callback_token` — ⚠️ it is
OURS, not a gateway credential, and its job is that an attacker must find a
secret URL before they can present a payload to be rejected.

⚠️ **`REAL_FAILED_CONSENT` STAYS.** It is a real PayU reply captured from
production on 2026-09-13, and it is the only proof that `_amount_paise` reads
`amt` rather than `amount` and never trusts `net_amount_debit`. Both bugs are
about a function §131 did not touch, so deleting it would have deleted the
evidence to tidy away a shape no longer on the wire.

### Two things caught while deleting

* ⚠️ **The first sweep took the Razorpay WALLET settings with the PayU block.**
  Those belong to delivery top-ups — a different product, a different endpoint,
  still live. Restored. The lesson is the obvious one about regexes over config.
* **The `@cashfreepayments/cashfree-js` SDK ships no types.** `declare module`
  with an empty body would have typed the whole package `any`; `types/cashfree-js.d.ts`
  declares only `load` and `checkout`, so anything else is a compile error until
  somebody adds it deliberately.

### Not done

* **Nothing has been charged.** Everything is tested against a stubbed gateway.
  The first real step is `python -m app.billing.preflight` against sandbox
  credentials, which now probes by reading an order that does not exist — a 404
  proves the credential resolved, a 401 proves it did not, and nothing is
  created either way.
* **The delivery wallet is still on Razorpay**, and is still equally un-live.
  §124 said the wallet should follow; it still should.


---

## 132. Diner payments now pass through NOKVO: settlement onboarding and expiry (2026-09-15)

**This reverses §73.1 for diner food payments.** NOKVO collects the order total
through Cashfree and instructs Easy Split to allocate the restaurant's share
when the kitchen accepts. The restaurant remains the food seller. Its share is
`order.total_paise - order.service_paise`; NOKVO retains the ₹7.50 service charge.
The food, tax and quoted delivery amount go in that share. A split instruction
is not proof that a bank settlement has completed.

**The restaurant-owned Pidge wallet remains separate.** We have not added a
Pidge recharge API or moved courier funding into diner checkout. The restaurant
still funds that wallet directly; receiving a Cashfree settlement does not
recharge it. §73.1 and §82's courier-wallet decision survives in that scope.

### Registering the account that receives the restaurant's share

Onboarding's Money step and the staff restaurant page collect the account
number, IFSC and account holder together, or leave all three unset for later.
The API normalises formatting before validating length, preserves leading
zeros, rejects partial details and whitespace-only holders, and limits the
holder name to Cashfree's 100-character boundary. These are format checks;
they cannot establish account ownership.

`orders.payments.ensure_vendor` registers the account with Cashfree, requesting
bank verification. Its stable vendor id and UUID idempotency key survive a
retry. If a request failed after Cashfree created the vendor, recovery links
only a remote vendor whose id and bank details match exactly. A registered
account cannot be changed through a generic restaurant PATCH: support must
coordinate and verify its replacement so the local record cannot silently
name a different destination from Cashfree.

The full account number is write-only at the restaurant API boundary. It is
not copied into staff audit logs or the browser's saved onboarding draft.
Reloading the draft requires re-entering bank details. The staff page shows the
holder and IFSC, and can retry a saved account without displaying its number.

**A gateway outage after creation does not hide the created restaurant.** The
create response still carries its id, terms link and a settlement warning.
Returning 503 after committing used to invite a second create and a slug
collision. Updates use the known id and remain retryable. Registration is not
verification: checkout reads Cashfree's current vendor status and refuses
anything other than ACTIVE.

### An abandoned payment has a deadline

The existing SLA loop expires non-demo `pending_payment` orders after 60
minutes, in bounded batches. A conditional update requires the order still to
be unpaid, and the cancellation, outbox event and diner notification commit
together. Repeated sweeps produce no duplicate cancellation. The message names
the payment timeout, not a kitchen that never saw the order, and does not claim
that an in-flight payment could not have happened.

The payment session receives the same expiry timestamp, and both checkout and
the public payment page refuse an expired window. The closed cart remains an
historical snapshot; a fresh order must recheck current menu availability and
prices rather than silently reopening the old cart.

A verified success arriving after cancellation is recorded and refunded in
full, including the service charge, without sending the order to the kitchen.
Expiry and capture use conditional writes so either winner leaves a coherent
state. Capture and the move to `new` commit in one transaction. The kitchen's
acceptance timer starts at `paid_at`, falling back to `created_at` for legacy
orders, so time spent paying does not consume the kitchen's response window.
Cancelled paid orders with no accepted refund are retried by the SLA loop;
refund ids remain deterministic across attempts.

### New legal versions, old evidence preserved

The restaurant agreement is **v3**, customer terms **v2**, customer privacy
**v3**, and restaurant privacy **v2**, effective 15 September 2026. They name
Cashfree Payments India Private Limited, explain diner collections and Easy
Split, disclose bank and payment record processing, and describe full refunds
for pre-acceptance cancellations and payments arriving after cancellation.
Restaurant privacy still names Razorpay for the separate delivery wallet.

Old markdown files and acceptance rows are unchanged. New acceptance links use
v3; this change does not fabricate acceptance by an existing restaurant or send
any messages asking it to accept. Operators must arrange acceptance of the
new collection terms before enabling diner payments for existing restaurants.

### Rollout and verification

The schema additions are in migration `c9f1e7b4a253`; existing orders receive no
invented payment history. `DINER_PAYMENTS_ENABLED` remains off by default and
`ORDERING_PILOT_RESTAURANT_IDS` scopes rollout (an empty list means all eligible
restaurants). Vendor registration and ACTIVE bank verification are separate
requirements. This work does not enable the production flag or take a payment.

Regression coverage exercises HTTP bank validation, saved-creation recovery,
matching and mismatching remote vendors, protected account edits, audit
redaction, abandoned-payment expiry, late successes, refund retries, and the
kitchen timer. Gateway calls in these tests are stubbed; successful tests are
not evidence of a live bank settlement.

API references used for the added request fields:
[Cashfree Create Vendor](https://www.cashfree.com/docs/api-reference/payments/latest/easy-split/create-vendor)
and [Cashfree Create Order](https://www.cashfree.com/docs/api-reference/payments/latest/orders/create-order).


### 132.1 The restaurant can add its settlement account in Settings

The restaurant dashboard's `/settings` page now includes the same account
holder, account number and IFSC form as staff onboarding, along with saved
registration details and a retry for accounts waiting to be registered.
`GET/PATCH /api/settlement` derive the restaurant from the authenticated session;
the request cannot select another restaurant or update unrelated settings.
The full account number remains write-only, and audit events record only which
fields changed. Bank validation, the registered-account edit guard and vendor
registration are shared with the staff routes. Existing registered accounts
still require a coordinated, verified replacement through support.

Delivery and settlement settings load independently, so an error loading one
section does not hide the other. Both screens use the same settlement card;
each supplies its own save endpoint so the merchant screen never calls a
staff-only API. HTTP regression tests cover unauthenticated access, tenant
isolation, validation, registration, saved-account retries and audit redaction.


---

## 133. The pay button named a price nobody had asked a courier about (2026-09-16)

*"Delivery fee is being calculated after the WhatsApp flow, so the bill that the
user is accepting is different."*

It was. `order_flow_v2.exchange` built the CONFIRM screen from
`calculate_totals` with no override — `restaurant.delivery_fee_paise`, the flat
fee — and that screen's footer is data-bound to `pay_label`, so the button read
**"Pay ₹466.50"** against an estimate. The courier was asked afterwards, in
`navigation.place` → `_price_delivery`, which describes itself as *"THE ONLY
PLACE A DELIVERY IS QUOTED"*.

### The estimate was defensible until 15 September, and stopped being so that afternoon

Two comments in `exchange` refused to quote there, both resting on one
guarantee: *"`navigation._price_delivery` already guarantees a diner is never
billed above the number they last saw, and asks when a quote comes back
higher."* That was true, and it held because a flow submission ran through
`checkout.review` — a screen that quotes BEFORE it shows its confirm button.

[§132](#132-diner-payments-now-pass-through-nokvo-settlement-onboarding-and-expiry-2026-09-15)'s
rollout turned `DINER_PAYMENTS_ENABLED` on in production at 18:55 IST on
15 September. The commit that shipped 52 minutes earlier — *"a diner who is
about to pay is not asked to confirm first"* — had made that review conditional
on payments being **off**. Neither change was wrong. Together they removed the
only screen that priced a delivery before anybody agreed to it, and left the
form's estimate as the last number a diner reads before a payment link is
minted:

    quote lower    applied silently    the link bills less than the button promised
    quote higher   a chat question     put to somebody who just pressed "Pay ₹466.50"

⚠️ **A NUMBER ON A BUTTON THAT TAKES MONEY IS A PROMISE.**
[§105](#105-the-last-thing-read-before-money-moves-did-not-name-the-money-2026-09-10)
already stated the general form of it — the last thing read before money moves
must name the money — and this is that rule one screen earlier.

### Where the price can honestly be asked

A courier needs a destination, so this is decided by when the address becomes
final.

**A saved address is final on the ADDRESS screen.** It is quoted there now, the
result recomputed through `calculate_totals` — still the only place a bill is
produced — and CONFIRM names the real total. The quote is **pinned** into the
session slot, and `submitted` hands it back as `delivery_paise_override`, whose
meaning does not change: *"already quoted, already confirmed"*. `place`
therefore does not ask a second time and cannot bill a third number. The pin
expires on `navigation._QUOTE_HOLD`, the existing single definition of how long
a quote is honoured; a stale one is dropped and re-quoted rather than billed.

**A typed address is not final** — Google's candidates are chosen on the CONFIRM
screen itself. So it keeps the flat estimate, both money lines say
"(estimated)", the footer says "Place order" rather than naming an amount, and
`place` prices it exactly as before, `confirm_higher_delivery` included.

⚠️ **AND A FEE THAT NOTHING CAN MOVE IS NOT AN ESTIMATE.** `settled()` asks
`registry.couriers_for`, not the account table: a restaurant on its own riders,
on a flat fee it absorbs the difference for, or with no usable courier — the
state of every restaurant on this deployment today — gets its exact amount on
the button, because `place` reaches the flat fee through that same call. The
first cut of this hedged on `self_delivery` and `flat_delivery_fee` alone and
would have marked every live bill "(estimated)" until a courier was connected:
a promise withdrawn because of a dependency nobody has plugged in, which is the
failure `app/chat/places.py` refuses to cause from the other direction.

The quote is deadlined at two seconds (`dispatch.QUOTE_DEADLINE_SECONDS`) and
fails soft, on a screen that already waits for Google.

### Verified

`tests/cart/test_flow_quote.py` — ten tests: the quote on the button, the same
number on the order row, the courier asked exactly once, a dearer quote NOT
re-confirmed after it was accepted, an expired pin re-quoted, a refusing
courier not reported as a price, the typed path promising nothing, the
no-courier and open-circuit deployments still naming their amount, and a
crafted `fee_paise` in the submission ignored — the fee is read from the
session slot the server wrote, never from the payload.

⚠️ **SEVEN OF THEM FAIL AGAINST THE PRE-CHANGE CODE**, checked by reverting the
three application files and running them. The two that pass both ways are the
flat-fee and no-courier cases, whose behaviour is deliberately unchanged.

Full suite: 3670 passed, 21 skipped.

### Not done, and deliberately

**A first-time diner's pay button still does not name an amount.** Making it
exact means CONFIRM stops being terminal: the candidate pick fires a
`data_exchange`, the server adopts the address and quotes, and a new terminal
PAY screen carries the settled total. That is a flow JSON change, so a new flow
object and `publish-flows.yml` — *"the one irreversible act in this
repository"* — plus one more round trip for the diner. Held as its own decision
rather than folded into a fix, and
[§116](#116-the-flow-was-fine-the-wabas-payment-method-was-not-2026-09-11)'s
payment-method block is still open, which is a poor moment to be republishing
checkout.

**This changes nothing about what production bills today**, because no
restaurant has a working courier: `quote_at_checkout` returns `None` after one
indexed query and the flat fee stands, exactly as before. It starts mattering
the moment a courier account goes live.


---

## 134. The rider a courier sent was invisible (2026-09-16)

"In track order, when ordered with Pidge, is the rider tracked?"

No. Every diner-facing surface read the rider from one place —
`tracking.live_run()` and `position_of()`, which are `DeliveryRun` and
`DeliveryPing` rows written only by `app/self_delivery/runs.py` for a
restaurant's OWN rider. An aggregator order writes a `deliveries` row and never
a run, so all three surfaces resolved to nothing:

| | own rider | courier |
|---|---|---|
| flow TRACK screen | "out for delivery · about 1.4 km away" | status alone |
| `/t/<token>` | "Ravi is on the way", km away | nothing — `riderVisible` false |
| `map.png` | door **D** + rider **R** | door marker only |

⚠️ **AND THE BUTTON THAT LEADS THERE SAYS "TRACK YOUR RIDER".** A surface that
names a thing it structurally cannot show is worse than one that omits it.

The data was already there. `deliveries` carries `courier_name`,
`courier_phone` and `tracking_url`, and `dispatcher._recheck` → `apply_status`
→ `_refresh` keeps them current on every poll tick *even when the status has not
moved* — a line written for exactly this and read by nothing but the merchant
console. `schemas/order.py` says so outright: *"THIS IS WHERE THE TRACKING
LINK LIVES, AND WHY IT IS NOT SENT TO THE DINER … the restaurant reads the link
off the console."*

### What now happens

`tracking.py` gains the courier half of the question it could only answer for
own riders: `courier_for` (the live `deliveries` row, gated on `LIVE` — the
dispatcher's own tuple, so "is this still being delivered" keeps one answer),
`rider_name_of`, `courier_link_of` and `courier_label_of`. The tracker screen
appends "Ramesh is on the way" to its status line, and `/t/<token>` renders a
courier card with the provider's own live page behind it.

⚠️ **THE RIDER GOES INTO `status`, AND THAT IS WHAT KEPT THIS OFF META'S
PUBLISH PATH.** A screen's `data` keys are declared in the flow JSON, this flow
is PUBLISHED, and Meta cannot update a published flow — a new key would mean a
new flow object and every tenant repointed at it. Four strings are bound on
TRACK and this reuses one, so the whole change lives in the endpoint. A test
asserts the screen gains no fifth key.

Three rules carried over from the own-rider path rather than reinvented:

* **First name only.** Somebody to greet at the door, not a personnel record.
* **Never the phone**, though `courier_phone` holds one. The self-delivery page
  publishes no rider's number either, and a courier's own page carries a masked
  call button. A test greps the whole response body for it.
* **Nothing after the journey ends**, which is `position_of`'s rule applied to
  a `deliveries` row: `LIVE` excludes `delivered`, `cancelled` and `failed`.

And one rule that is new: **a booking is not a person.** `rider_name_of`
requires `assigned` or `picked_up`, because `courier_name` on a job no rider has
accepted is either absent or the provider's placeholder, and "Ramesh is on the
way" about it would be a lie with a name in it. A link without a rider is still
offered — it is where the provider says what is happening — and it does not
invent someone to go with it.

### Still not done, and none of it is in this change

⚠️ **THERE ARE NO COURIER COORDINATES ANYWHERE, SO THERE IS NO MARKER ON OUR
MAP.** `rider_lat`/`rider_lng` stay null for every aggregator delivery, and not
because the trip ended. Uber Direct *does* send a position —
`event.courier_update` — and `app/api/delivery.py` deliberately drops it:
*"Rendering it is a frontend project; it is not a status change."* Pidge's
measured API surface (`/login`, `/quote`, `POST /order`, `GET /order/{id}`,
`PUT /order/{id}`) has no location endpoint at all, and whether its order
response carries rider coordinates is unknown and answerable only against a live
delivery. The provider's page is therefore the only live position an aggregator
order has, which is what this hands over.

**Pidge callbacks are still dropped on the floor.** `app/api/delivery.py:_read`
handles shadowfax and uber_direct and returns `None, None, None` for everything
else, so every Pidge update waits for a poll tick. A Pidge branch needs their
callback contract MEASURED, not remembered — `pidge.py`'s header is a list of
what guessing cost.

**Nothing is pushed to the diner.** "Your rider has picked up your order" needs
an approved template, for the reason `schemas/order.py` gives: the courier is
assigned hours after the diner last typed, outside Meta's 24-hour window.
`self_delivery/notify.py` is the proven shape — platform number, URL button
carrying a token, positional body parameters.

⚠️ **AND ONE READ IN THIS CHANGE IS UNVERIFIED.** `pidge._booking` takes
`trip.tracking_url or data.tracking_url`, a guess-shaped line in the one file
whose header insists every contract was measured. If Pidge returns no such
field, `courier_link_of` is simply `None` and the diner still gets the rider's
name and the status — the unknown costs a feature, not a page. It cannot be
settled until Pidge is connected at all, which
[§133](#133-the-pay-button-named-a-price-nobody-had-asked-a-courier-about-2026-09-16)'s
closing note also waits on.

### Verified

`tests/self_delivery/test_courier_tracking.py` — ten tests across both
surfaces: the rider reaching the page and the flow screen, first-name-only, the
phone absent from the whole response body, no invented position, an unaccepted
dispatch naming nobody, a link offered before assignment without a rider
attached, a finished delivery showing none, an order with no courier unchanged,
and the screen gaining no fifth data key.

Full suite: 3680 passed, 21 skipped. Frontend builds and type-checks.


---

## 135. Pidge's callbacks were being thrown away without a word (2026-09-16)

[§134](#134-the-rider-a-courier-sent-was-invisible-2026-09-16)'s phase two.
`app/api/delivery.py:_read` handled shadowfax and uber_direct and then said:

```python
    if provider is not CourierProvider.uber_direct:
        return None, None, None
```

Pidge is a `CourierProvider`, so `POST /api/webhooks/delivery/pidge/<token>`
authenticated, acked, reached the handler — and was dropped there **with no log
line at all**. Every Pidge update therefore waited for `dispatcher._recheck`'s
next poll, and no evidence that a callback had ever arrived existed anywhere.
That is the failure the credential refusal had two days earlier: *"two greps
across the API logs, 30 minutes and 2 hours, both empty, for a failure that had
definitely happened."*

### The contract is still unmeasured, so the parser measures it

⚠️ **NOTHING HERE INVENTS AN ENVELOPE.** `pidge.py`'s header is a list of what
guessing that provider cost — *"EVERY CONTRACT BELOW WAS MEASURED, NOT
REMEMBERED"* — and Pidge has never sent us a callback to read. So `_read_pidge`
assumes only the one Pidge shape that WAS measured, the order object
`GET /order/{id}` returns and `_booking` already parses, in the two ways a push
could plausibly carry it: wrapped in `data`, or posted bare. Accepting both is
cheap; picking one and being wrong is a provider that looks connected and never
updates anything.

**And when it cannot read a payload, it logs the payload's SHAPE.** Key names
and value types, nested five deep — because Pidge's own object hides the
interesting part at `data.trips[].rider.name` and a shallower walk would print
`{'data': {'trips': ['…']}}` and answer nothing. ⚠️ **THE KEYS, NEVER THE
VALUES**: this payload carries a diner's address and a rider's mobile, the names
are what identify the contract, and the contents are what must not reach a log.
The first real callback therefore tells us what to fix rather than vanishing,
which is how an unmeasured contract becomes a measured one without a document.

### Three details that are not obvious

⚠️ **THE STATUS IS MAPPED EXPLICITLY, NOT THROUGH `_booking`.** That helper
defaults an unrecognised status to `booked`, which is right for a poll —
`track()` is asking about an order it knows exists — and wrong for a push, where
an unknown event is not a status change and must be ignored the way Uber's and
Shadowfax's are. The DETAILS still come from `_booking`, so there remains one
reading of a Pidge order in this codebase rather than two.

⚠️ **`source_order_id` IS NOT A KEY TO MATCH ON.** It is the reference we sent —
our own order code — while `deliveries.external_id` holds Pidge's id, which is
what `book()` stored and `track()` polls. Exactly the trap `_read_shadowfax`
documents about `order_id`: matching on ours would resolve the wrong column
while looking like it worked.

⚠️ **`fallback_fee=0`, BECAUSE A PUSH IS NOT A PRICE.** `status._refresh` skips
a falsy value, so a callback that omits the fee cannot blank what booking
actually charged.

**No signature.** Whether Pidge signs a callback is unknown, so the high-entropy
path token is the whole check — the Shadowfax position, stated rather than left
as an apparent omission beside `_signed`. If they do sign, that check is added
beside the token and never instead of it.

### It cannot fire yet, and that is a Pidge-side step

⚠️ **NOTHING IN PIDGE'S MEASURED API REGISTERS A CALLBACK URL.** `/login`,
`/quote`, `POST /order`, `GET /order/{id}`, `PUT /order/{id}` — there is no
webhook endpoint to call, so this cannot be automated from here the way a Meta
subscription can. The URL has to be given to Pidge:

```
POST {PUBLIC_BASE_URL}/api/webhooks/delivery/pidge/{DELIVERY_CALLBACK_TOKEN}
```

`DELIVERY_CALLBACK_TOKEN` is in Key Vault as `delivery-callback-token`. ⚠️ **IT
IS PLATFORM-WIDE, NOT PER-TENANT**, so it must not be surfaced in the merchant
console — a restaurant operator holding it could push a status for any other
restaurant's delivery. It belongs to NOKVO staff and to whoever talks to Pidge.

Until that registration happens this branch never runs, and the poll remains the
only path — which is the same state the code was in, minus the silence.

### Verified

`tests/delivery/test_pidge_callback.py` — twelve tests: the wrapped and bare
carriages, assignment and pickup advancing the row, redelivery changing nothing
twice, a late event not walking it backwards, an omitted price not blanking the
booked fee, our own reference refused as a key, an unmapped event ignored rather
than read as `booked`, a callback for a delivery we never booked dropped, and an
unreadable payload naming its keys while its address and phone number stay out
of the log.

⚠️ **EIGHT OF THE TWELVE FAIL AGAINST THE PRE-CHANGE CODE.** The four that pass
both ways assert that nothing changed — which the old silent drop also satisfied,
by doing nothing at all. They are kept because they stop being free the moment
this parser exists.

Full suite: 3692 passed, 21 skipped.

### Still ahead

Phase 3 — a courier's position on our own map — remains blocked on the same
unknown [§134](#134-the-rider-a-courier-sent-was-invisible-2026-09-16) records:
nothing stores one, Uber sends one we drop, and Pidge's measured surface has no
location endpoint. Phase 4 — telling a diner their rider has the food — still
needs an approved template for the 24-hour window. And all of it still waits on
Pidge being connected at all.


---

## 136. One callback URL per restaurant, and the lookup that could have crossed tenants (2026-09-16)

"Each restaurant has its own Pidge account, so that has to be connected. How
does the callback look per restaurant?"

It did not. [§135](#135-pidges-callbacks-were-being-thrown-away-without-a-word-2026-09-16)
shipped one URL with one platform token, and asking that question exposed two
independent problems with it — one of which was already latent.

### The secret was the wrong shape

`app/api/delivery.py`'s docstring defends a single URL, and it is right about
the case it describes: *"Uber registers a single callback per app and knows
nothing about our tenants."* That account is OURS and there is one of it.

Pidge is not that. The URL has to go INSIDE the restaurant's own Pidge account,
so whoever registers it holds the secret — and `DELIVERY_CALLBACK_TOKEN` is
platform-wide. Handing it to a restaurant gives that tenant a key that can push
a status, a rider's name and a tracking URL onto **any other restaurant's**
delivery.

### And the lookup was already unsound

```python
    ).scalars().first()
```

`handle_callback` resolved a delivery by `(provider, external_id)` alone. That
is correct exactly while a provider's ids are globally unique — true of one
Uber account. ⚠️ **A PROVIDER EACH RESTAURANT HOLDS ITS OWN ACCOUNT WITH NEED
ONLY MAKE IDS UNIQUE WITHIN AN ACCOUNT**, so two restaurants holding the same
Pidge order id is not a freak collision, it is the expected consequence of an
account each — and `.first()` would have picked one and written to it.

This was latent before today: Shadowfax accounts are per-restaurant too. AWBs
are probably globally unique, which is luck rather than design.

### What now happens

`courier_accounts.callback_token` (migration `d4a1c7e93b58`, UNIQUE, nullable,
nothing backfilled — a token is a credential and minting one nobody asked for
creates a live URL no one knows exists). The route accepts either kind of
token: the platform one, which names no tenant and keeps Uber exactly as it
was, or an account's, which resolves to a `restaurant_id` the handler then
scopes its lookup by. The lookup is **by provider as well**, so a Pidge
account's token cannot authenticate a Shadowfax callback.

⚠️ **AND AMBIGUITY IS NOW REFUSED RATHER THAN RESOLVED BY GUESSING.** Two rows
matching means the update is dropped and an error logged that says to register
the account's own URL. Dropping an update is recoverable — the poll still runs.
A cross-tenant write is not. **This is the half that is right whatever Pidge
answers about per-account URLs**, and it is why it was not left until they do.

⚠️ **THE TOKEN IS MINTED ONCE AND IS NOT ROTATED ON A RECONNECT.** A reconnect
is usually somebody retyping a password; rotating there would silently break a
URL they registered with Pidge weeks ago, and updates would stop with nothing on
either side saying why. `POST /api/delivery/partner/callback` is the explicit
replace — the old URL dies immediately, which is what makes a leaked one
revocable, and it is also how an account connected before today gets a token
without retyping verified credentials.

### In the console

The Pidge card on the delivery settings page shows the restaurant **their** URL,
truncated to `…/pidge/••••abcd` with a Copy button, the same reasoning that
shows a stored credential as `••••4f2a`: copying puts it on the clipboard
without it ever being on screen to be photographed. Replace is a two-step
confirm that says what it costs. The platform token appears nowhere in this
surface and must not.

### Verified

`tests/delivery/test_callback_scope.py` — nine tests: an account token naming
its restaurant, the platform token naming none, a token refused across
providers, an unknown token refused, a null token unreachable, two restaurants
sharing one external id not crossing, an unscoped ambiguous callback moving
neither row, one row still applied when nothing is ambiguous, and a scoped
callback for the wrong restaurant matching nothing.

Five more in `tests/api/test_delivery_settings.py`: connecting mints a URL that
is not the platform secret, reconnecting does not invalidate it, replacing is
explicit and changes it, replacing without an account is a 404, and no
`PUBLIC_BASE_URL` yields no half-built address.

Four more in `tests/delivery/test_callback_token_migration.py`, run against a
real engine: the column arrives, two accounts cannot share a token, every
account without one coexists (which is what makes "backfill nothing" possible),
and the downgrade takes it away again. ⚠️ THE MIGRATION USES
`batch_alter_table`, the idiom `c3d81f6a4e29` set for exactly this job: SQLite
has no ALTER for constraints, so the first version of it would have worked on
Postgres and failed against the database this repo tests with.

`tests/delivery/test_callback.py`'s client fixture now needs a session, which is
itself the honest signal that authenticating a per-account token costs a
database read on a request the route may still refuse.

Full suite: 3712 passed, 21 skipped. Frontend builds and type-checks.

### Still unknown

Whether Pidge supports a per-account callback URL at all. If they only accept
one URL per integration, the per-account token buys nothing for them and we fall
back to the platform URL — at which point the ambiguity refusal is the only
thing standing between us and a cross-tenant write, and their order ids being
globally unique stops being a detail and becomes a requirement. That question is
now in the registration note alongside the payload shape and the signature.


---

## 137. Phase three is blocked on a fact, so the fact is now measurable (2026-09-16)

[§134](#134-the-rider-a-courier-sent-was-invisible-2026-09-16) left one thing
open: a courier's rider on OUR map, with a marker and a distance, the way a
restaurant's own rider already has. Everything that question depends on is
decided except one fact, and it is not a design fact.

**Nothing stores a courier position, and there is currently nowhere to get one.**

* Uber Direct sends one — `event.courier_update` — and `app/api/delivery.py`
  drops it deliberately: *"Rendering it is a frontend project; it is not a
  status change."* ⚠️ **BUT UBER IS NOT IN ROTATION.**
  `delivery_providers_enabled` is `["pidge", "shadowfax"]`, so building the
  store and the rendering against Uber's feed would be a working feature for a
  provider no restaurant uses, verified against a payload this deployment never
  receives.
* Pidge's measured endpoints — `/login`, `/quote`, `POST /order`,
  `GET /order/{id}`, `PUT /order/{id}` — contain no location call at all.

So the whole of phase three rests on: **does `GET /order/{id}` carry
coordinates once a real rider is moving?**

### Why that could not simply be looked up

Every other Pidge contract in this codebase was measured by sending a
deliberately incomplete body and reading the provider's own validation back.
⚠️ **THERE IS NO EQUIVALENT TRICK FOR A FIELD THAT ONLY EXISTS ONCE SOMEBODY IS
RIDING A BIKE.** It cannot be provoked from an empty request, and writing the
parser first is precisely the mistake `pidge.py`'s header is a list of — §53:
*"a test written from a guess tests the guess."*

### What was built instead

`_note_position_contract`, called from the `track()` poll the dispatcher already
makes on every live delivery. It parses no position, stores none and renders
none. It says, **once per process**, whether coordinate-shaped keys are in the
payload and WHERE:

```
pidge order payload CARRIES coordinate-shaped keys at
  data.trips[].rider.location.latitude, data.trips[].rider.location.longitude
  — a courier position is available and the map work in §134 is unblocked
```

…or that there are none, and that the provider's tracking link therefore stays
the only live position an aggregator order has.

⚠️ **THE PATHS, NEVER THE VALUES**, for the reason `_shape` gives one file over:
a rider's live location is a named worker's position and the diner's address is
in the same payload. Key paths identify a contract; the numbers behind them must
not reach a log.

⚠️ **ONCE PER PROCESS, NOT ONCE PER POLL.** The dispatcher re-checks every live
delivery on a tick, and the same line on each would bury the answer in noise it
created itself.

⚠️ **AND A KEY HOLDING A DICT IS NOT A COORDINATE.** Neither is a string that
merely mentions one. Both would answer "yes, buildable" for a payload no rider
can be drawn from — a false positive here costs a schema and a render path
built on nothing.

### Reading it without SSH

`Diagnose -> pidge` is a new closed-choice task: 24 hours of everything Pidge
has said — this contract line, [§135](#135-pidges-callbacks-were-being-thrown-away-without-a-word-2026-09-16)'s
callback shapes, and a refused credential. Twenty-four hours because the
position line is said once per process: it lands just after a deploy or a
restart, never on a routine tick, and a shorter window would usually miss it.

Read-only, and safe to read precisely because both instruments log key names
rather than contents.

### What happens next, and it is a fork

**If the answer is yes:** a position store (the `DeliveryPing` shape is already
the right one), a writer on the poll and on Uber's dropped `courier_update`, and
`tracking.position_of` generalised to answer for either kind of rider — at which
point §134's map and its "about 1.4 km away" line work for a courier with no
further decisions.

**If the answer is no:** phase three is closed rather than pending, the
provider's tracking link stays the answer, and §134's courier card is the
finished feature rather than an interim one. **That outcome is worth as much as
the other**, because it stops the map being re-proposed every few weeks by
somebody who assumes it was never tried.

### Verified

`tests/delivery/test_pidge_position_contract.py` — eleven tests: coordinates
found and their paths named, none found and the consequence stated, the numbers
and the rider's name and phone absent from the log, said exactly once across
five polls, a malformed payload not failing the poll, five parametrised shapes
including the two false positives above, and `track()` actually asking.

Full suite: 3723 passed, 21 skipped.


---

## 138. Phase four was already decided against, and the real gap was next door (2026-09-16)

[§134](#134-the-rider-a-courier-sent-was-invisible-2026-09-16) listed a fourth
phase: tell the diner their rider has picked the food up, citing the 24-hour
window and an approved template as what it would cost. **Both halves of that
were wrong, and looking at why found a gap worth more than the feature.**

### It was not blocked. It was removed, on purpose

`app/orders/notify.py` says so:

> ⚠️ THREE OF THESE WERE REMOVED WHEN THE TRACKER BECAME LIVE … `ready` and
> `out_for_delivery` used to arrive as their own messages because the tracker
> was baked at send time and could not show them. It is now a data-exchange
> flow that reads the order on every open, so those two said nothing the diner
> could not already see — notification for its own sake, three pings for one
> meal.

`NotificationKind.order_out_for_delivery` still exists; nothing queues it. And
the rule for the two that stayed is stated in the same breath: *"`cancelled` and
`order_slow` STAY, AND MUST … the product reaching out to say something the
diner cannot otherwise learn."*

⚠️ **§134 STRENGTHENED THAT ARGUMENT RATHER THAN WEAKENING IT.** A pickup push
would have said "your rider is on the way, here is where they are" — which is
now precisely what the tracker shows. The feature was obsoleted by the phase
that preceded it.

And the template premise was wrong too: pickup lands thirty to sixty minutes
after the diner ordered, comfortably inside the customer-service window.
`schemas/order.py`'s "a courier is assigned hours after a diner last typed"
describes the tracking LINK at booking time, not a pickup on a live order.

### What the same rule does point at

Apply the test honestly and one delivery event passes it, the one nobody was
looking at. When no courier will take an order, `dispatcher._give_up`:

* marks the delivery `failed` and writes the reason on the row,
* logs an error,
* and **deliberately does not touch the order** — `app/orders/sla.py`'s
  precedent, "only a human can decide what happened to real food".

All correct. All invisible. The order stays `preparing`, and the tracker reads
the ORDER — so a diner who opens it sees *"being cooked now"* for as long as the
problem lasts, and one who does not open it learns nothing at all. The food is
cooked, nobody is coming, and the only surface that says so is a console the
diner cannot see.

⚠️ **THAT IS THE SHAPE §28 CALLED MANDATORY**, applied one stage later: a diner
whose order quietly stops moving has been ambushed by the system's silence.

### What it says, and what it refuses to say

`NotificationKind.order_undeliverable`, queued from `_give_up`.

⚠️ **IT MAKES NO CLAIM ABOUT MONEY.** `slow_order_warning` can say "you haven't
been charged" because nothing had been; with diner payments on this order IS
paid for, and a false reassurance is worse than none. A test greps the body for
`charge`, `refund` and `₹`.

⚠️ **AND IT DOES NOT SAY THE ORDER IS CANCELLED**, because it is not.
`_give_up` explicitly refuses to decide, so a message announcing a decision
would be the system making the call it just declined to make. It states what is
true and promises a person — which is exactly what leaving the decision to one
arranges.

### Two mechanics worth keeping

⚠️ **A SAVEPOINT, NOT A BARE `add`.** `notifications.event_key` is UNIQUE and
that constraint IS the deduplication, but `deliveries` is one row per ATTEMPT —
a second dispatch for the same order reaches `_give_up` again, and two replicas
can reach it at once. A plain insert would turn the EXPECTED duplicate into an
`IntegrityError` that rolls back the whole tick and loses the `failed` write
beside it. The idiom is `app/cart/idempotency.py`'s, for the reason it gives.

⚠️ **AND NOT FOR A DEMO ORDER**, the exclusion every sweep in `sla.py` already
makes: a rehearsal must not put a real message on a real phone.

**No migration.** `notification_kind` is `Enum(native_enum=False)` — a plain
VARCHAR with no CHECK constraint, verified against the live database by
`d5b83f1c9a47` and relied on again by `c9f1e7b4a253`. The column is sized from
the longest member, which is `order_out_for_delivery` at 22; `order_undeliverable`
is 19 and fits in what is already there.

### Verified

`tests/delivery/test_undeliverable_notice.py` — seven tests: the diner is told,
the body names no money, it does not announce a cancellation and the order is
genuinely untouched, a second failed dispatch does not ping them again, the
`failed` write survives beside the notice, a demo order reaches nobody, and a
successful dispatch stays silent.

⚠️ SIX OF THE SEVEN FAIL AGAINST THE PRE-CHANGE CODE. The seventh asserts the
delivery is still recorded as failed — unchanged behaviour, and kept because it
stops being free the moment a notice is queued in the same transaction.

### What is NOT built, and will not be

The pickup push. It is recorded here as **decided against twice** — once when
the tracker became live, and once today — so that the next person to notice
that `order_out_for_delivery` exists and fires nothing finds the reason rather
than the absence.


---

## 139. Pidge's form has two fields, and our URL only had one (2026-09-16)

The webhook was configured on Pidge's side, and it could never have worked.
Their dashboard asks for two things:

```
URL         https://dine.nokvo.org/api/webhooks/delivery/pidge/
Auth Token  ihwrPt9o_JVkPkaG…
```

Both halves were wrong against what
[§136](#136-one-callback-url-per-restaurant-and-the-lookup-that-could-have-crossed-tenants-2026-09-16)
built, and neither would have announced itself.

### The URL 404s

⚠️ **MEASURED AGAINST PRODUCTION, NOT REASONED ABOUT.** `POST` to that address
returns **404**, with and without the trailing slash, because the route only
matched `/{provider}/{path_token}` and a clean URL has no token segment. Every
callback Pidge sent would have vanished into a 404 while their dashboard showed
the integration as configured and our logs showed nothing at all — the same
shape of silence [§135](#135-pidges-callbacks-were-being-thrown-away-without-a-word-2026-09-16)
was written to end.

⚠️ **AND THE PROVIDER'S FORM DECIDES THE SHAPE, NOT US.** A form with separate
URL and token fields will be filled in with a clean URL by anybody; expecting an
operator to paste `…/pidge/<43-character-secret>` into a field labelled "URL"
while leaving the field labelled "Auth Token" empty is a design that loses.

### The token is not one we minted

Same length, same alphabet, different value — checked against Key Vault rather
than assumed. Authentication here is by VALUE, so it would have been refused
even with the URL corrected. Whatever produced it, our side has never seen it.

### What changed

The clean URL is now a route, and the secret may arrive in a header.

⚠️ **A SECRET IN A URL IS THE WEAKER PLACE FOR IT** — path segments reach access
logs, proxy logs and error reports, and cannot be redacted after the fact. So
the header form is supported rather than merely tolerated. The path form stays
because Uber and Shadowfax are registered that way already and a working
integration is not worth breaking for tidiness.

⚠️ **EVERY PLAUSIBLE HEADER IS READ, AND THAT COSTS NOTHING.** Pidge does not
document which one carries the token. Authentication is by value — it must equal
a secret we minted — so widening where we look cannot admit anybody; it only
decides whether a correctly configured provider is understood or 404s in
silence. `Bearer ` is stripped, because Pidge's own login token already carries
that prefix (this file's first trap) and a provider echoing one back is entirely
plausible.

⚠️ **AND THE SUCCESSFUL CALLBACK NAMES ITS HEADER.** Which field a provider uses
is exactly the sort of undocumented contract this integration keeps being bitten
by, so the first one that authenticates writes the header name down — the same
instrument-instead-of-guess move `_read_pidge` and `_note_position_contract`
already make.

A refusal logs WHICH FIELDS WERE TRIED and never their contents: a request that
failed because a token was wrong is precisely the one whose token must not be
written to a log.

### What an operator has to paste

Today, the platform token — it is the only one that exists until a Pidge account
is connected in the console, because a per-account token is minted on connect.

⚠️ **THAT IS AN INTERIM AND IT IS THE EXPOSURE §136 EXISTS TO REMOVE.** The
platform token sitting in one restaurant's Pidge dashboard can push a status
onto ANY restaurant's delivery. Acceptable with a single pilot restaurant;
not acceptable at ten. The swap is one paste, and the console shows the
per-restaurant URL the moment the account connects.

### Verified

Seven tests in `tests/delivery/test_callback_scope.py`: the clean URL with a
header token, the trailing-slash form, a `Bearer` prefix stripped, the path form
still working, the token from the dashboard above refused, nothing at all
refused, and a refusal naming the fields it tried while the secret it tried
stays out of the log.

Full suite: 3743 passed, 21 skipped.


---

## 140. Paying restaurants: Cashfree Payouts, and a button a person presses (2026-09-16)

Easy Split is not coming. `7b7e473` made NOKVO hold each restaurant's share and
`app/orders/settlements.py` turned that into a payable somebody reads off a
screen and types into a bank. This replaces the typing.

### Most of it already existed, which is the first thing to know

* **The restaurant's bank details** — [§132.1](#1321-the-restaurant-can-add-its-settlement-account-in-settings)
  collects holder, account number and IFSC in the console, write-only at the
  API boundary, with a guard against silent replacement.
* **The calculation** — `settlements.py`. The debt is `orders.split_at IS NULL`,
  the share is the total minus NOKVO's ₹7.50, and refunded or unaccepted orders
  are excluded because *"paying a restaurant for an order they refused is the
  mistake this arrangement makes easy and Easy Split made impossible"*.
* **The API** — three `/api/ultra/settlements` routes, settling by NAMED codes.

What was missing was a screen and a gateway. ⚠️ **A REPORT NOBODY OPENS IS THE
SAME AS NO REPORT** — `settlements.py` said so about itself, and then lived for
a day behind an API with nothing rendering it.

### The shape, and the one decision that set it

**Everything is automated except the moment money leaves.** A loop computes
batches; a person releases one. The alternative — a fully automatic transfer —
was considered and rejected on a single argument: a bug in the share
calculation pays every restaurant on the platform the wrong amount before
anybody sees a screen. The same reasoning `publish-flows.yml` applies to
publishing a flow: the irreversible act stays behind a deliberate human action.

    PayoutBuilder (900s)   builds `queued` batches, confirms released ones
    a person               releases
    Cashfree Payouts       moves the money
    PayoutBuilder          asks how it ended, stamps `split_at` on success

### What the schema had to get right

**The amount is FROZEN at queue time.** `settlements` can always recompute what
is owed now; a transfer has to keep meaning what it meant when it was sent, or
the money that left and the money we think left stop matching.

⚠️ **`split_at` IS STAMPED ON SUCCESS, NEVER ON QUEUE.** A batch that fails must
leave its orders owed — stamping early marks money settled that no bank moved,
and the debt vanishes from the only report that shows it.

That correct choice creates a window where an order is both `split_at IS NULL`
and already inside a batch somebody is about to release. Without a second
mechanism every surface built on `_owed` shows it again: the Settler tab offers
it, and the next build queues it twice. Hence `payout_items.live`, and
`settlements._owed` now excludes anything a live item claims.

⚠️ **AND THE OBVIOUS WAY TO ENFORCE "ONE LIVE BATCH PER ORDER" DOES NOT EXIST IN
POSTGRES.** A partial unique index over `payouts.status` — `WHERE payout_id IN
(SELECT … FROM payouts …)` — is rejected: **subqueries are not allowed in index
predicates.** It reads correctly, passes review, and fails at the production
migration. `live` is a flag the predicate can evaluate without leaving the row,
written in exactly one place, and the item row SURVIVES a failure because "what
was in the batch that failed" is the first question anybody asks about one.

### What the gateway code admits about itself

⚠️ **CASHFREE PAYOUTS IS A DIFFERENT PRODUCT FROM CASHFREE PAYMENTS.** Different
host, different credentials, different activation, usually an IP allow-list.
`restaurants.cashfree_vendor_id` is an Easy Split VENDOR and is NOT reused — a
beneficiary is a different object, and an id minted by one product handed to the
other fails at the transfer, with money in flight.

⚠️ **AND EVERY CONTRACT IN `app/payouts/cashfree.py` IS UNVERIFIED.** No NOKVO
deployment has Payouts credentials, so unlike `pidge.py` — whose header is a
list of things it MEASURED — nothing there has been sent to a live endpoint. The
module says so in its own docstring rather than letting a reader assume
otherwise, and three things reduce what that costs: the refusal body is kept
verbatim, an unexpected SUCCESS is logged by its KEYS, and `transfer` is
idempotent on our own id so a call whose answer we never saw can be repeated.

The auth shape is the likeliest thing to be wrong. Cashfree has shipped two —
an older `/payout/v1/authorize` bearer exchange and a newer header pair. The
newer one is used because it matches the client next door; the symptom of
guessing wrong is a 401 on the first call, and the alternative is named in the
docstring.

### The three states money can be in, and the one that would hurt

    queued     computed, nothing sent, orders spoken for
    released   at the gateway, NOT ours to cancel, orders still unstamped
    paid       confirmed, `split_at` stamped
    failed     orders returned to the owed pool

⚠️ **AN UNREACHABLE GATEWAY IS NOT A FAILED PAYOUT**, and this is the most
dangerous line in the feature. `CashfreeError` carries a status only when
Cashfree actually answered; without one the call never landed and a transfer may
yet be in flight. Failing the batch there would return its orders to the owed
pool for a second batch to pay. So it stays `queued`, with the same
`transfer_id`, which is what makes the retry safe rather than a second payment.

⚠️ **AND "STILL MOVING" IS THE DEFAULT VERDICT.** `cashfree.settled` returns
`None` for any status it does not recognise, which leaves the batch released. An
in-flight transfer read as failed is the same duplicate payment by another
route.

### Refunds after a payout are absorbed, and counted

The decision on this feature was that a refund on an already-settled order is
NOKVO's to eat rather than netted off the restaurant's next batch. ⚠️ **THAT IS
UNCAPPED, SO THE ONE THING IT MUST NOT ALSO BE IS INVISIBLE** — which is exactly
the criticism `settlements.py` makes of the payable this replaces.
`refunded_after_payout()` counts it and the Settler tab shows it.

### Verified

`tests/orders/test_payouts.py` — twenty-five tests. Building: the total equals
the items, nothing is sent, a restaurant with no bank details is skipped rather
than failed, an unaccepted order is never in a batch, a minimum holds a small
balance back. Claiming: a queued order leaves the owed report, and building
twice does not queue it twice. Closing: paying stamps, a redelivered
confirmation stamps nothing twice, releasing stamps nothing at all, a failed
batch gives the orders back and can be rebuilt with a NEW transfer id.
Releasing: an unreachable gateway leaves it queued, a refusal fails it, a
released batch cannot be released again, the stored beneficiary is not
re-derived, an unrecognised status waits. And the boundary itself: the loop
queues and confirms and never sends.

⚠️ **THE GATEWAY IS STUBBED IN ALL OF THEM, AND THE FILE SAYS SO.** These prove
the ledger behaves, not that the contract is right.

Full suite: 3774 passed, 21 skipped. Frontend builds and type-checks.

### What this still needs before a rupee moves

1. **Cashfree Payouts credentials** — a separate client id and secret, separate
   activation, and the droplet's egress IP registered in their allow-list. None
   of it exists; Key Vault holds only the Payments pair.
2. `PAYOUTS_ENABLED=true`, which is off by default and checked before a release
   rather than before a build.
3. A first release watched by somebody, because item 1 is also what turns every
   unverified contract above into a measured one.


---

## 141. Seven days of a plan, paid for by nobody (2026-09-17)

A restaurant may be onboarded onto a **7-day free trial** instead of a first
payment. It unlocks the 6-month plan's features, it closes on day 7, and a
restaurant may do it **once, ever**.

⚠️ **THIS REVERSES TWO DECISIONS THIS CODEBASE ARGUES FOR AT LENGTH.** Both
reversals are deliberate and narrow, and neither is routed around quietly —
which is the point of writing them down here rather than leaving a reader to
find them in a diff.

### Reversal one: §124's hard gate

> nothing trades before the money has moved once

`golive.paid()` still means exactly that and is **untouched**. What changed is
one line: `ready_to_open` now asks `entitled()`, which is
`paid() OR trialling()`.

⚠️ **DO NOT WIDEN `paid()` TO INCLUDE A TRIAL.** Everything that asks "has this
restaurant actually paid us" — `why_not`, the reports, whatever is added next —
would begin answering yes for a restaurant that has paid nothing, and the
distinction `entitled` exists to draw would be gone. A test asserts `paid()` is
still false for a trialling subscription, for that reason alone.

### Reversal two: billing closing a kitchen

`golive.py` says in capitals that `open_if_ready` writes `accepts_orders = True`
and **nothing in `app/billing/` ever writes it false** — a rule protecting
§71.6, where a failed charge does not switch a paying restaurant off because a
bank outage is not a decision to stop paying and the diners notice first.

`trial.expire_due` is the first thing in billing to write it false. The
difference is the whole justification:

    §71.6   a restaurant that HAS paid, whose gateway had a bad afternoon
    here    a restaurant that has never paid, at the end of a window it was
            told the length of before it started

⚠️ **THE EXCEPTION MUST STAY THIS NARROW.** Widened to `past_due` or
`cancelled`, it becomes precisely the branch §71.6 forbids.

### Expiry reuses the state machine rather than extending it

    status     trialing -> pending_mandate    (already outside `SERVING`)
    kitchen    accepts_orders = False          (new orders stop)
    in flight  untouched                       (cooking and delivery finish)

`pending_mandate` is where a newly onboarded restaurant already sits, so
**conversion needs no bespoke path**: the owner completes the ordinary checkout,
the first charge lands, and `open_if_ready` reopens the kitchen through the gate
that was always there. The trial is a seven-day detour that rejoins the road.

⚠️ AND NOTHING IN FLIGHT IS TOUCHED. Cancelling live orders to enforce a billing
state would put a real meal on the floor over a subscription question.

### What it grants, and what it deliberately does not

`TRIAL_PLAN_CODE = "reminders_6"`, because `campaigns.require_plan` reads
`BY_CODE[plan_code].marketing` and nothing else — a trial that left the code
alone would unlock nothing.

⚠️ **`priority` STAYS FALSE, AND THAT IS LOAD-BEARING.** §64 constrains paid
placement in discovery, and a free trial buying promoted ranking would put an
unpaid restaurant above paying ones under fairness rules written for money. Only
the 9- and 12-month plans carry it; a trial is not one of them.

Marketing SPEND is unaffected: campaigns are charged per message
(`marketing/pricing.py`), so a trial buys the ability to compose, not free
messages. That keeps the abuse surface small.

### Once, ever — and the one way it leaks

`subscriptions.trial_started_at` is set once and **never cleared** — not on
expiry, not on conversion, not on cancellation. `restaurant_id` is UNIQUE on
that table, so the row IS the restaurant's record.

⚠️ **IT LEAKS THROUGH DELETION, AND THAT IS KNOWN RATHER THAN OVERLOOKED.**
Deleting a restaurant cascades its subscription, so delete-and-recreate earns a
fresh trial. Closing that needs a key which outlives the restaurant — owner
phone or GST in a table with no foreign key, the trick `admin_audit_log` uses to
survive exactly this. **Deliberately not built until reps are known to hold
delete rights**, because the cost of the wrong key is chasing a restaurant that
legitimately re-onboarded.

### No mandate, so conversion has to be chased

The decision taken with this work was a genuinely free trial: no card, no UPI
mandate, nothing registered. That removes the friction the trial exists to
remove and it means **nothing converts on its own**. The staff subscription card
therefore shows "3 days left — then new orders stop until a plan is paid for",
and replaces the price line rather than sitting beside it: "₹7,500 a month for 6
months" is what they will owe if they convert, not what is happening, and
printing both invites a rep to read the wrong one to an owner who has paid
nothing.

### What is NOT built

**WhatsApp reminders to the owner at day 5 and 6.** `wallet/warn.py` shows the
shape — a template to `restaurant.owner_phone` — and it needs an APPROVED META
TEMPLATE, which is a review cycle rather than a code change. The same wall
[§138](#138-phase-four-was-already-decided-against-and-the-real-gap-was-next-door-2026-09-16)
hit. Until then the countdown lives in the console and a person does the
chasing.

### Verified

`tests/billing/test_trial.py` — sixteen tests: `paid()` did not widen, the
status serves, the plan grants marketing and never priority, terms are still
required, a second trial is refused, an EXPIRED trial still counts as used, a
paid or cancelled subscription cannot take one, expiry stops new orders, an
unexpired trial is left alone, orders in flight are untouched, expiring twice
closes nothing twice, paying afterwards reopens through the ordinary gate, and
the countdown never reads zero while the kitchen is open.

⚠️ AND ONE EXISTING TEST CHANGED MEANING RATHER THAN BEING PATCHED.
`test_an_unconfigured_deployment_does_nothing_quietly` asserted the billing tick
does nothing without Cashfree credentials. Trial expiry runs ABOVE that gate —
a trial is a clock, not a charge — so the tick still sweeps, and a companion
test now pins that: without it, a deployment with no gateway would keep every
trial open forever, and the restaurants most likely to be on one are exactly
those a deployment is still being set up around.

No enum migration for `trialing`: `Enum(native_enum=False)` creates no CHECK
constraint — verified against the live database by `d5b83f1c9a47` — and the
column is sized from `pending_mandate` at 15, where `trialing` is 8.

Full suite: 3791 passed, 21 skipped.


---

## 142. The nav shows what the plan bought (2026-09-17)

Marketing and Analytics are now hidden from a restaurant whose plan does not
include them. Two things turned up on the way that mattered more than the nav.

### The console could not answer the question, and the shortcut was already wrong

`/api/auth/me` returned `id, name, restaurant_id, role, facebook_linked,
google_bound`. No plan. The only subscription endpoint is staff-scoped, so a
restaurant cannot read its own.

The obvious shortcut is `lib/api.ts`'s copy of `PLANS`: given a code, derive the
features in the browser. ⚠️ **THAT TABLE HAD ALREADY DRIFTED.** Its `Plan` type
carries `priority` and **no `marketing`** — the flag that actually gates
campaigns — so it could not answer the question at all, and would have answered
a neighbouring one wrongly the moment somebody added the field by hand.

So `app/billing/entitlements.py` computes it server-side and `/me` carries it.
⚠️ ON THE SESSION RATHER THAN A SECOND REQUEST: a nav that fetches its own
entitlements shows every tab for a beat and then removes some, which reads as
the page breaking.

⚠️ **AND HIDING IS AN AFFORDANCE, NEVER A BOUNDARY.** `campaigns.require_plan`
and `analytics.require_analytics` refuse the requests and would still refuse
them if `NavBar.tsx` were edited in a browser. A tab is not a permission, and
the file says so where somebody changing it will read it.

### Hiding the Analytics tab would have been theatre

`app/api/analytics.py` had **no plan gate at all** — only tenant scoping. Every
plan including `basic_1` could read it, while the pricing sheet sold "Customer
activity/performance analytics" from the 3-month plan upward. Hiding the tab
would have left the data one URL away and left the next maintainer believing a
gate existed.

So the gate is real now, at the router level — the `/api/ultra` arrangement, for
the reason it gives: a convention decays, a dependency does not.

⚠️ **THIS TAKES SOMETHING AWAY FROM `basic_1` RESTAURANTS THAT HAVE IT TODAY.**
That is the deliberate consequence of making the sheet true, not an oversight.
Anyone on the cheapest plan who has been reading those pages stops being able
to, and that is worth saying to them rather than letting them find out.

### A third flag, on purpose

`Plan.analytics` is added rather than reading `Plan.marketing`, even though the
two cover exactly the same plans today.

⚠️ **THE MATCHING SETS ARE THE REASON, NOT THE COUNTER-ARGUMENT.** One flag
meaning two things works right up until a plan sells one without the other, and
on that day the bug is a restaurant losing a feature it pays for or gaining one
it does not. It is the mistake this dataclass already warns about twice — never
read `unlock` — reached from the other direction.

### What the trial did for free

A trialling restaurant carries `reminders_6`, so Marketing and Analytics appear
for the week and go when it expires. Neither gate needed to know a trial exists.

### Verified

Three new tests in `tests/cart/test_analytics.py`: the cheapest plan gets 402,
no subscription at all gets 402 (`require_plan`'s existing "an absent
subscription is a refusal, not a pass"), and a trialling restaurant reads
normally.

⚠️ AND THE EXISTING ANALYTICS FIXTURE NOW STATES ITS PLAN. It had no
subscription, so every test in that file began failing with a 402 the moment the
gate existed — which is the gate working. The fixture says `reminders_6` out
loud rather than inheriting an entitlement by accident.

A group that empties disappears with its separator: filtering the links but
keeping the group would leave a hairline divider with nothing either side of it.

Full suite: 3794 passed, 21 skipped. Frontend builds and type-checks.


---

## 143. The flow diners actually use never asked for consent (2026-09-17)

"In flows, are the users ticking to get their personalizations stored and also
for marketing messages?"

**No.** And it was a silent regression, not a decision.

### What each form asked

`app/chat/flow.py` — §44's static flow — has carried four opt-ins since §26:

    terms    REQUIRED   I accept the Terms and Privacy Policy
    taste    optional   Remember what I like, so other NOKVO restaurants…
    promos   optional   Send me offers and new dishes from {restaurant}
    save     optional   remember this address

`order_flow_v2` and `order_flow_v3` had `terms` and `save`. **Zero occurrences of
`taste` or `promos` in either file, and no comment anywhere explaining the
omission** — so it reads as an oversight when the newer forms were written, not
as a choice.

⚠️ **AND V3 IS THE FORM DINERS REACH.** `diagnose checkout` shows restaurant 1
on v3 flow `1787675402657355`, published; the static flow is the fallback rung
of §103's ladder. So the consequence was concrete:
`ConsentSource.checkout` — a value the model defines as *"Ticked in the cart
Flow while placing an order"* — named a source **nothing could produce**.
Marketing consent could only arrive from the chat opt-in prompt or a restaurant
recording it by hand.

### One implementation, because there being two is what caused this

`CartFlow._record_consent` and the marketing block beside it lived on the static
flow's submission path. Both moved to `navigation.record_checkout_consent`,
which v2's `submitted` now calls too. Two implementations of one consent rule is
exactly how the second flow shipped without it.

### Required, and not required, and why the line is there

⚠️ **THE TWO NEW TICKS ARE NOT `required`, AND THAT IS THE WHOLE COMPLIANCE
POSITION.** The request that prompted this work was that a diner should have to
accept both to place an order. That is the pattern **DPDP forbids** — consent
conditioned on a service it is not needed to provide is not freely given — and
a coerced opt-in is not an opt-in under Meta's rules either, where a marketing
complaint lands on the WhatsApp integration this entire product runs on.

`flow.py` already said so beside the same boxes, which is the strongest evidence
it was a regression rather than a reversal:

> *"Sharing tastes across restaurants is a different permission from agreeing to
> the terms of this order, and DPDP requires consent to be specific and
> unbundled — a single box meaning both is the exact pattern it forbids."*

`terms` stays required because that is the contract for the service itself.
Different kind of thing.

### Three smaller rules carried across rather than reinvented

⚠️ **MISSING MEANS NO.** A message minted by the PREVIOUS flow object sends
neither field. Failing open there would consent every diner still holding one.

⚠️ **`promos` IS NEVER PRE-TICKED**, though `taste` is seeded from the previous
answer. A pre-ticked marketing box is a setting somebody has to notice to
escape; `taste` reflecting what they already said is the opposite — it stops the
screen silently revoking a permission they gave.

⚠️ **THE LABEL NAMES THE RESTAURANT**, because "offers from us" is not something
a diner can agree to — "us" is not a party. The label IS the agreement, so
widening what is sent means bumping `MARKETING_CONSENT_VERSION`.

### ⚠️ THIS NEEDS A REPUBLISH BEFORE ANY OF IT REACHES A DINER

Two new fields and two new data keys on a PUBLISHED flow. Meta cannot update a
published flow, so v2 and v3 must be re-provisioned as new objects and published
— `publish-flows.yml`, *"the one irreversible act in this repository"* — and
every tenant repointed. Until that happens the deployed code is correct and the
form on a diner's phone is the old one, which sends neither field and therefore
consents to nothing.

### Verified

Eight tests in `tests/cart/test_order_flow_v2.py`: the four ticks exist and are
separate, ONLY `terms` is required, the marketing label names the restaurant,
`promos` is never pre-ticked while `taste` is seeded, both answers travel in the
exchange payload, a ticked box records consent, and a message from the old flow
object consents to nothing.

Two existing tests in `tests/taste/test_checkout_consent.py` now target
`record_checkout_consent` rather than the method that no longer exists — and
needed a real restaurant fixture, because the shared function writes BOTH
permissions and the marketing row has a foreign key.

Full suite: 3801 passed, 21 skipped.


---

## 144. Menus priced with the GST already in them (2026-09-17)

`restaurants.prices_include_gst`. False — the default, and what every existing
row already does — adds `tax_rate` on top of the menu price. True says the price
already contains it.

    exclusive   tax = subtotal × 5%            total = subtotal + tax + delivery + service
    inclusive   tax = subtotal − subtotal÷1.05 total = subtotal + delivery + service

On ₹500 of food: exclusive bills ₹525 with ₹25 of tax; inclusive bills ₹500 with
₹23.81 of tax already inside it.

### ⚠️ THE OBVIOUS IMPLEMENTATION IS A FILING ERROR

"Prices include GST" reads like "set the tax to zero", and it is not.
`app/invoicing/service.py` builds a REAL tax invoice from `orders.tax_paise`,
splits it into CGST and SGST, and prints it under the RESTAURANT'S OWN GSTIN. A
zero there is a document understating the tax collected, issued in their name,
against their registration.

So the flag never changes WHETHER there is tax — only where it comes from. It is
added, or it is extracted; it is always broken out.

Three consequences, all of them load-bearing:

**The taxable value stops being the subtotal.** `invoices.taxable_paise` was
`order.subtotal_paise` unconditionally. On an inclusive menu the subtotal IS the
tax-inclusive figure, so the taxable value is what remains after the tax comes
out — otherwise `taxable + cgst + sgst` does not equal the line total on the
face of the document.

**The tax is derived by SUBTRACTION, not a second multiplication.** `subtotal −
subtotal÷(1+rate)` and `subtotal × rate÷(1+rate)` are algebraically identical
and only the first guarantees `taxable + tax == subtotal` to the paisa. An
invoice whose parts do not add up to its own line total is one a tax officer
asks about. A test walks several quantities, because an odd subtotal is the case
that does not divide cleanly.

**`orders.tax_included` is a snapshot, not a join.** Reading the restaurant's
CURRENT flag when an invoice is built would restate an already-issued document
every time somebody flipped the switch — the failure
`invoices.tax_rate_percent` and `orders.delivery_address_text` are both frozen
copies to prevent.

### The receipts had to change too, and that is not cosmetic

⚠️ **ON AN INCLUSIVE MENU THE LINES DO NOT SUM TO THE TOTAL.** The tax is inside
the subtotal, so a receipt listing it as another line shows a column that adds
up to more than the amount charged. `CartTotals.tax_included` exists so a
renderer can tell, and two surfaces read it:

* the WhatsApp receipt says `(includes GST ₹23.81)` rather than `Tax ₹23.81`;
* the flow's CONFIRM screen stops adding the tax to its Items line.

A diner who adds up a receipt and gets a different number stops believing the
next one.

### Defaults

⚠️ **FALSE EVERYWHERE, AND NOTHING IS BACKFILLED.** Every restaurant today has
tax added on top; a default of True would silently reduce the price of every
order on the platform and understate the tax on every invoice issued afterwards.
`false` is the historically accurate answer for every row that exists.

### Verified

Four tests in `tests/cart/test_service.py`: exclusive adds it on top and the
total is the sum of its parts; inclusive extracts it, keeps a real tax figure
and does NOT add it again; taxable and tax sum to the menu price across several
quantities; and the same cart is cheaper by exactly the tax when the flag is on.

Full suite: 3807 passed, 21 skipped.

### Not built

A console control. The flag is reachable only through
`PATCH /api/admin/restaurants/{id}` — deliberate for one deploy, because getting
it wrong on a live menu changes every price, and staff can set it while the
behaviour is watched.

---

## 145. Third-party delivery is switched off completely (2026-09-17)

**Only in-house delivery remains.** Every restaurant carries its own orders with
its own rider. No courier is quoted, booked, or paid — Pidge, Shadowfax and Uber
Direct are all out of rotation, platform-wide.

The trigger was cost: Pidge is an aggregator brokering porter/wefast/shadowfax
(`app/delivery/pidge.py`), and its margin sits on top of every trip. Rather than
shop for a cheaper aggregator, the model changes — the kitchen delivers.

### The one-line switch, and why it is not enough on its own

`settings.delivery_providers_enabled = []` is the whole off-switch. It is read in
exactly one place, `registry.build_courier`, and everything downstream follows
from it: the fan-out has nothing to fan out to, `_has_courier` is false so no
`deliveries` row is written, the dispatcher has nothing to pick up, and
`order_flow_v2.settled()` reports every bill as exact instead of "(estimated)".

**But that line alone would have stranded orders, silently.** Dispatch is a fork,
and each arm has its own guard:

    orders/service.py:611     returns early if restaurant.self_delivery
    self_delivery/runs.py:93  returns early if NOT restaurant.self_delivery

A restaurant sitting between them — couriers gone, switch still false — matches
**neither**. Its food is cooked, nobody is assigned to carry it, and no
`deliveries` row and no `delivery_runs` row is written, so the failure is
invisible in the console too. Every restaurant on the platform would have gone
through that window.

So the config change and migration `c81f4a27e6d3` are halves of one change and
ship in one deploy, migration first — the order `scripts/deploy.sh` already runs
things in. `Restaurant.self_delivery` now defaults **true**, and both
`app/api/courier.py:set_mode` and `app/api/admin.py` refuse to set it false.

### What the migration refuses to do

It raises rather than assuming, twice, because a data migration that quietly did
the right thing on today's empty tables would do the wrong thing on the day
somebody ran it against a database that was not empty:

| Guard | Why it stops |
|---|---|
| any `delivery_wallets.balance_paise > 0` | Prepaid money can never be spent down once couriers are gone. It is owed back, and a refund is a payout a human makes — not something a migration decides inside a deploy. |
| any live `deliveries` row | A booked delivery is a rider already driving. Turning the dispatcher off underneath one strands real food that nothing is watching any more. |

Both are covered in `tests/delivery/test_in_house_migration.py`.

### §58's wallet rule inverted, and had to

The rule was: *you may not go in-house while the delivery wallet still holds
money* — spend it down, then switch. That made an empty wallet an exit rather
than a dead end.

With no couriers it becomes a trap: "spend it down first" can never be satisfied,
so the rule would refuse the only mode that exists, and a restaurant would be
locked out of delivering at all by money it cannot use. It is removed from
`app/api/courier.py` and `app/api/admin.py`, and replaced by the migration guard
above — which puts the same decision in front of a human **before** the cutover
instead of in front of a restaurant after it.

⚠️ **NO MONEY IS MOVED BY ANY OF THIS.** Refunding a funded wallet is a
deliberate, separate act. The migration simply refuses to proceed until it has
happened.

### The NULL-fee rule moved from refusing to seeding

`self_delivery_fee_paise` is nullable because NULL means "never configured" and 0
means "free delivery, deliberately" — a real choice that must not be re-asked
forever. That was enforced by refusing to switch self-delivery ON without a fee.

The switch is always on now, so that rule stopped describing a moment anybody
chooses anything and started firing on unrelated requests — renaming a restaurant
whose fee column happened to be NULL would be refused, for a field the request
never mentioned. It is replaced by seeding from `delivery_fee_paise`, which is
what the restaurant already advertises and what its diners were already being
charged, so no bill moves. **One rule, three places, identical:** the migration,
`create_restaurant`, and `update_restaurant`.

Making somebody *choose* deliberately still happens — in the onboarding wizard
(`components/admin/onboarding/draft.ts`), in front of the person choosing.

### Adapters survive; the forms that lead nowhere do not

README §73's rule holds: coming out of rotation is configuration, never deletion.
`app/delivery/pidge.py`, `shadowfax.py`, `uber.py`, their tests, and every
`courier_accounts` row are untouched — the migration sets `enabled = false`
rather than deleting anything, and `tests/delivery/test_registry.py` proves each
adapter still assembles the moment its name goes back in the list.

The console UI is the exception, and deliberately so. About 440 lines went from
`app/(console)/delivery/page.tsx` — the mode toggle, the partner connect form,
the callback-URL panel, the Pidge wallet readout. A form is not an adapter: it
asks an owner to go and fetch API credentials, type them in, and wait for a probe
that can now never book anything. Leaving it reachable would spend a restaurant's
afternoon on a dead end. It is recoverable from git.

Onboarding's "who delivers" question is gone for the same reason — a radio group
with one option is a worse version of a sentence. The money step now states that
the kitchen delivers and asks only for the fee.

### What this does not touch

Diner-facing ordering is completely unchanged: the WhatsApp flows, the cart, GST
(§144), payments and the order tracker all behave exactly as before. "Third-party"
here means the courier that carries the food, never a channel that takes an order
— `app/api/self_delivery.py:22` draws that line and it still holds.

### Putting couriers back

Not a single line. `delivery_providers_enabled` is necessary but not sufficient:
every restaurant is now on `self_delivery`, and a self-delivering restaurant
ignores couriers entirely, so a lone config edit would only start quoting third
parties for kitchens that are not using them. It needs that line, a per-restaurant
decision about who delivers, the API refusals lifted, and the console UI restored
from git.

## 146. Delivery is priced by the kilometre (2026-09-18)

**The kitchen's own delivery fee stopped being one number and became a rate.**
`restaurants.self_delivery_fee_paise` — a flat charge a diner paid whether their
door was 400 metres away or eight kilometres — is now
`self_delivery_per_km_paise`, and what a diner pays is that rate times the
distance from the kitchen to their address. The cap moves with it: **₹30 a
delivery becomes ₹10 a kilometre.**

The flat fee was never a price, it was an average. A kitchen charging ₹39
overcharged the neighbour and subsidised the diner on the far edge of its
radius, and the only lever it had was to raise the number on everybody.

### The whole change is one multiplication, in one place

    app/delivery/pricing.py:self_delivery_fee_paise(restaurant, distance_km)

`CartService.calculate_totals` calls it and nothing else does. Every screen,
receipt, invoice and Flow field reads the result out of `CartTotals` — the same
rule the tax already follows, and the reason a delivery charge cannot come to
mean two things on two surfaces.

Distance is **straight-line**, `app/core/geo.py`, the same haversine discovery
uses. A rider travels further than that — `app/couriers.py` puts the road factor
at about 1.4 in Hyderabad — so the error is always in the diner's favour, and
the number is one both sides can check on a map. A road factor would have made
every bill depend on a constant nobody outside one file has ever seen.

### ⚠️ THE FEE CANNOT EXIST UNTIL AN ADDRESS DOES, AND THAT IS THE WHOLE COST

A cart is looked at far more often than it is ordered, and it has no address.
So a per-kilometre kitchen has, for most of the conversation, a delivery charge
that is **certainly not free and not yet a number** — a state the flat fee never
had and no renderer knew how to say.

The obvious implementation is the bug: `delivery_paise` is 0 in that state, and
every surface would print "Delivery ₹0" or, in the checkout Flow, the words
"Delivery included" — an offer of free delivery, made on the cart screen, which
the address screen then charges for. `CartTotals` therefore carries two more
fields, and `unpriced_delivery` is the question every renderer asks:

| Surface | Before an address | After |
|---|---|---|
| WhatsApp cart (`render.cart_summary`) | "Delivery ₹10/km — added once you share your address" | "Delivery ₹39" |
| Checkout Flow (`order_flow_v2.money_lines`) | "Delivery ₹10/km", total marked "(estimated)", button says "Place order" | exact total, button says "Pay ₹466.50" |
| Address screen (`order_flow_v2.address_data`) | "Items, tax and the ₹7.50 service fee come to ₹448.50. Delivery is ₹10/km and is added once you choose an address." | "Total ₹487.50, including tax, delivery and the ₹7.50 service fee." |
| v3 cart screen (`order_flow_v3.cart_data`) | "Total ₹448.50 + delivery, ₹10/km" | — (this screen is always before an address) |
| The model's facts (`composer._facts`) | "₹10 per km … up to 8 km", cart total marked "so far" | the computed line |
| The demo agent (`agent.py`) | "Delivery: ₹10/km, added with your address" | the amount |

`money_lines` forces `exact = exact and not totals.unpriced_delivery` rather
than trusting its caller: a button that names an amount is a promise, and the
one thing that must never happen is naming one that is missing its delivery
line.

⚠️ **THE ADDRESS SCREEN IS THE ONE THAT WOULD HAVE HURT.** Its sentence read
"Total ₹448.50, **including tax, delivery** and the ₹7.50 service fee" — written
when delivery was flat and genuinely in that number. On a per-kilometre kitchen
it named a final amount on the exact screen where the diner is one tap from
supplying the address that creates the charge. A total that is about to grow
must not be introduced with the word "including".

### `settled()` inverted, and that is not a detail

`order_flow_v2.settled` answers "is the fee already final with no address?" and
listed three ways to be certain, the first of which was **the restaurant's own
rider**. That is now the one certain *no* — and since §145 it is every kitchen
on the platform. Most Flow screens say "(estimated)" today where they used to
name a total, and the screen that follows the address names the settled one.

### One extra tap, on the paths with no screen of their own

`navigation._price_own_rider` prices the address and, when the cart showed a
rate rather than an amount, asks once before placing:

> Delivery to that address is ₹39 — 3.9 km at ₹10/km. That makes it ₹466.50 in
> total. Nothing has been ordered yet.

⚠️ **IT IS NOT `confirm_higher_delivery` WITH DIFFERENT WORDS.** That one names
a gap ("₹39 as shown, ₹94 to your address — ₹55 more") because a courier came
back dearer than a number the diner had read. There is no such gap here: the
cart never showed a delivery figure, so the confirmation shows its working
instead, every part of which is checkable — the rate is the restaurant's own
setting, the distance is a straight line on a map.

It only appears where nothing else could show the number: a saved-address tap, a
typed address, a Google-resolved pick. The checkout Flow and fast checkout price
their own CONFIRM screens and pass `delivery_paise_override`, which suppresses
it.

⚠️ **AND NOTHING IS PINNED, UNLIKE A QUOTE.** `rate × distance` is the same
answer in an hour, so `place` re-deriving it after the tap cannot disagree with
what was agreed to. `calculate_totals` still ignores the override on this path —
it only ever carried a courier's price — and that now costs nothing, because the
recomputation lands on the same figure by construction.

### What the migration does, and the bills that move

`d4b1c72ae905` **adds** `self_delivery_per_km_paise`, copies each restaurant's
flat fee into it capped at 1000 paise, and leaves `self_delivery_fee_paise`
exactly where it was.

⚠️ **IT RENAMED THE COLUMN FOR ABOUT AN HOUR, AND THAT WAS A BUG — §147.** The
argument for renaming was real: a second column is a flat fee sitting in the
table for some future reader to charge by mistake. It is outweighed by *when*
migrations run — `build → migrate → up -d`, so the PREVIOUS release is still
serving while the schema moves. Every query that release makes against
`restaurants` names the old column explicitly, so a rename is `UndefinedColumn`
on the ordering path for the length of the deploy, and permanently if the
release then rolls its containers back without reverting the schema. `deploy.yml`
states that rule in as many words; this now obeys it.

The old column is therefore live-but-unread for exactly one release. Nothing
reads it — `app/models/restaurant.py` does not map it and
`SELF_DELIVERY_FEE_CAP_PAISE` is gone — and the drop is a one-line migration in
the next release (see "Still to do").

⚠️ **EVERY EXISTING VALUE CHANGES MEANING AND SOME BILLS MOVE.** A kitchen on
₹25 flat now charges ₹10/km (capped down): ₹10 at one kilometre, ₹40 at four.
Nothing can guess what each kitchen would have chosen, and deriving a rate from
a flat fee is arithmetic with no meaning behind it — so the migration copies the
number across, caps it, and the console asks each kitchen to confirm a rate they
can now actually reason about. NULL stays NULL and 0 stays 0, and the downgrade
now loses nothing at all: the original flat fee is still in its own column.

### §145's seed is deleted rather than translated

§145 replaced a refusal with a seed: a NULL rider fee was filled from
`delivery_fee_paise` in `create_restaurant`, `update_restaurant` and the
migration, so an unrelated PATCH could not be refused over a column it never
mentioned.

That copy is now meaningless — one is rupees per delivery, the other rupees per
kilometre — and worse than meaningless, because at the ₹10 cap it would hand the
**maximum legal rate** to every restaurant advertising ₹10 or more, and bill
their diners for it. So the seed is gone, the refusal stays gone, and NULL
simply charges nobody. "Charging a diner an invented number is worse than
charging nothing" (`app/cart/service.py`) decides it.

Where somebody is still made to choose is in front of a person: the onboarding
wizard's money step refuses to continue with the field blank, and the console's
delivery page opens straight into its editor when the rate is NULL.

### The console states the bill, not just the rate

An owner cannot price "₹10/km" in the abstract; the question they are answering
is "what will my diners pay?". Both cards — the owner's `/delivery` page and
staff's `SelfDeliveryCard` — work one sum over `delivery_radius_km`, the longest
trip that kitchen has agreed to make: *"A diner 8 km away — the edge of where you
deliver — pays ₹80."* The rate is capped; the radius is what bounds the bill.

### The assistant answers with the rate, and refuses to estimate

`composer._facts` used to hand the model `delivery_fee_paise` — the courier's
advertised fee, which no bill on this platform has charged since §145 — so "how
much is delivery?" was answered with a number nobody would ever be billed. It
now states the rate, the radius, and that the exact charge follows the address;
`DELIVERY_RULES` rides along (the conditional pattern `POPULARITY_RULES`
established) and tells the model not to work out a particular delivery and never
to present a cart total with a pending delivery line as final. The model is not
doing the arithmetic — it is being stopped from inventing it.

### Pidge is gone from the delivery tab, and from what a diner reads

§145 removed the courier UI; this removes the last places the word was still on
a screen. `/dine`'s "Who delivers my order?" answered "Pidge, Uber Direct, or
the restaurant's own rider — whichever is cheapest", which stopped being true in
§145, and the console's delivery page no longer names a third party anywhere,
including in the comments an owner never sees but a reader of this codebase
does. The adapters are untouched, per §73: `app/delivery/pidge.py` and its
tests still assemble the moment a provider name goes back in the list.

### Verified

    tests/delivery/test_per_km_migration.py    the old column survives, cap,
                                               NULL/0, a lossless downgrade
    tests/cart/test_delivery_quote.py          rate × distance, the one ask,
                                               no coordinates, no rate
    tests/cart/test_delivery_wording.py        every surface that has to say
                                               "not priced yet" — cart, address
                                               screen, v3 cart, confirmation —
                                               and the model's facts and rules
    tests/cart/test_flow_quote.py              saved address exact, typed
                                               address estimated
    tests/api/test_self_delivery.py            the ₹10/km cap, NULL left alone,
                                               unrelated PATCH not refused

3,837 backend tests pass; `tsc --noEmit` and `eslint` clean.

### Not built

No minimum delivery charge and no free-delivery threshold: both are pricing
policy, and the argument for each is a conversation with restaurants rather than
a default this change gets to pick. A ₹2 delivery for a 200-metre order is a
real consequence of pure per-kilometre pricing and is left visible rather than
papered over with a floor nobody agreed.

Road distance stays out for the reason above — the bill would depend on a fudge
factor. If it ever goes in, it belongs in `journey_km` and nowhere else.

## 147. The cutover blocked itself on a delivery nobody was carrying (2026-09-18)

**§145 and §146 never reached production.** Both deploys failed at the same
line, a day apart:

    RuntimeError: 1 delivery/deliveries are still live. Let them land (or
    cancel them in the console) before turning couriers off — this migration
    will not strand food that a rider is already carrying.

Nobody was carrying anything. The row was `pending`.

### The guard asked a different question from the one it was written for

`c81f4a27e6d3` refuses to take couriers out of rotation while food is with one,
and its comment says exactly what it means: *"A booked delivery is a rider
already driving."* Then it borrowed the list from `app/models/delivery.py`:

    LIVE = pending, quoted, booked, assigned, picked_up

`LIVE` is correct — for the question it was written for. It backs
`uq_live_delivery_per_order` and the dispatcher's candidate query, both of which
ask *"is this order still being delivered?"*, and for those `pending` counts: a
row exists, the dispatcher owns it, a second attempt must not be started.

The migration asks *"is a rider already carrying somebody's dinner?"* For
`pending` and `quoted` the answer is no, always. `pending` is written in the
same transaction as the order's status change, **before any courier is asked**;
`quoted` means a price came back and nothing was booked on it. In both, the food
is still in the kitchen and no third party has accepted anything.

⚠️ **AND ON THIS PLATFORM IT WAS UNREACHABLE BY CONSTRUCTION.** `courier_accounts`
has never held a single row — the diagnostic confirms it — so that `pending` row
could never have been dispatched to anybody. The cutover was refused on behalf
of a rider who did not exist, and the fix the message asked for ("let them land")
could never happen.

So the guard now blocks on `booked`, `assigned` and `picked_up` only, and the
rows nobody took are **resolved rather than left**: `failed`, with `last_error`
naming §145. Leaving them would be worse than blocking — `uq_live_delivery_per_order`
is partial on exactly those states, so the row would keep reading as live for an
order no courier will ever take.

### And then it blocked again, one state further along

The next deploy stopped on `delivery #1 (order 11, booked, courier ref
NDH6XDSWC)` — which is what the improved message was for, and it settled in one
round trip what two days of counting had not.

A dispatch row is only evidence of a rider **while its order is still live**. A
delivery stays `booked` until a callback moves it, and no callback can ever
arrive once the courier account it belonged to is gone (this platform has none
at all) — so `booked` is where such a row stays forever, including long after
its order was delivered or cancelled. Refusing on one of those protects nobody:
no rider, and no food for weeks.

The guard joins `orders` and blocks only when the order is in `IN_FLIGHT` —
`new`, `preparing`, `ready`, `out_for_delivery`. Accepted rows on finished
orders are **printed and left exactly as they are**: their orders are over, so
nothing reads or retries them, and `booked` may well be the truth about a
delivery that happened and was never called back. Rewriting a status to tidy the
table would be inventing an outcome.

⚠️ **THE MESSAGE NOW NAMES THE ORDER CODE, NOT THE ROW ID.** `order 11` is an
integer nobody outside the database can look up; `NDH6XDSWC` is what the console
and the diner both show, which is the difference between a refusal somebody can
act on and one they can only read.

### A refusal that names one number is not actionable

"1 delivery/deliveries are still live" is all a deploy log said. Not which
order, not which courier, not whether a rider existed — and the table is not
reachable from a laptop (§diagnose's own reasoning: production Postgres admits a
short list of IPs). Two separate people-hours went into a row that a single line
of output would have settled.

It now names them: `delivery #4 (order 77, picked_up, courier ref PDG-9)`.

### The diagnostic had closed the only window onto that table

`diagnose courier` is the read-only task that reads `deliveries`, and it returned
early before reaching it — twice over:

| early return | when | since |
|---|---|---|
| "no courier providers are in rotation" | `delivery_providers_enabled` is empty | §145 — permanent |
| "no courier_accounts rows" | nobody has connected one | true on this platform since launch |

Both are the *intended* state of the product, so the branch that reads the
delivery rows had become dead code the day §145 shipped. A diagnostic that hides
a table in the configuration the product actually ships in is a diagnostic for a
deployment that no longer exists.

`_delivery_rows()` is split out and both paths fall through to it, and it lists
the live rows separately from the tally — those are the only ones that can block
a migration or hold the unique index against a retry.

### ⚠️ AND THE PER-KM MIGRATION WOULD HAVE BROKEN THE SITE ON ITS WAY IN

Found while fixing the above, not in production — §146's migration **renamed**
`self_delivery_fee_paise`. Migrations run between `build` and `up -d`, so the
PREVIOUS release serves traffic against the new schema for the length of the
window, and SQLAlchemy names every column explicitly: each read of `restaurants`
would have been `UndefinedColumn` — ordering, console, admin API — and
permanently so if the release then failed and rolled its containers back, which
`deploy.yml` does **without reverting the schema**. It says so itself: *"a schema
change must stay backward-compatible with the release before it."*

It now adds the column and leaves the old one for one release. The drop is
§146's "Still to do".

### What this does not do

It does not touch the wallet guard, which refused nothing here and is the one
that protects somebody's money. It does not weaken the food guard: a courier
that has accepted still stops the cutover, still changes nothing, and now says
which order to chase.

### Verified

    tests/delivery/test_in_house_migration.py   booked/assigned/picked_up on a
                                                LIVE order refuse and change
                                                nothing; the same on a finished
                                                order does not block; pending
                                                and quoted resolve to failed;
                                                the refusal names the order code
    tests/delivery/test_per_km_migration.py     the old column survives the
                                                upgrade; the downgrade is lossless

3,846 backend tests pass.

### The rule this is the third instance of

A tuple that encodes "still in play" for one subsystem is not a safety
definition for another. `LIVE` was right about its own question and silently
wrong about this one, and the borrowing looked like good practice — one
definition, no drift — right up until it refused a release on behalf of nobody.

§142 is the same argument made in time rather than after the fact: `Plan.analytics`
is a third flag even though it covers exactly the plans `Plan.marketing` does,
because "one flag meaning two things works right up until a plan sells one
without the other". A shared constant is only shared while both readers are
asking the same question. Where a guard protects something physical — a rider,
somebody's money — it spells out its own states next to the sentence that says
why, and pays the duplication.

---

## 148. The Maps key could call thirty-five APIs; it needs two (2026-09-19)

The in-house delivery system depends on Google in exactly two places, and both
were already working before this section existed:

| What | Service | Where |
| --- | --- | --- |
| Address autocomplete and details | `places.googleapis.com` — Places API (New) | `app/chat/places.py:38-39` |
| The tracking map's D and R markers | `static-maps-backend.googleapis.com` — Maps Static API | `app/api/self_delivery.py:357` |

That is the whole list. Nothing else here calls Google: a rider's position comes
from the browser's `watchPosition` (`app/r/[token]/page.tsx:97`), and distance is
the local haversine in `app/core/geo.py` — not Distance Matrix, not Routes.
Address components come out of the Details field mask, so **the Geocoding API is
not a dependency either**, which is the one most likely to be enabled on the
assumption that it is.

### What was actually wrong

Both were enabled and both worked. The problem was the key.

Google's Maps Platform onboarding creates its keys with an `apiTargets` list of
**all thirty-five Maps APIs** and no application restriction at all — no IP
allowlist, no referrer rule. Two such keys existed here, created a second apart
on 2026-09-03, identical to each other. Verified from a laptop that is not the
droplet: the key answered, which is the proof that no application restriction
was in force. It also reached Geocoding and the legacy Places API, neither of
which any line of this codebase calls.

⚠️ THE DEFAULT LOOKS LIKE A RESTRICTION AND IS NOT. The console shows an API
restriction list, so the key reads as "restricted" at a glance. A list naming
every API Google sells restricts nothing. This is why the fix is *narrowing* a
list rather than adding one, and why it is easy to look at this screen and
conclude it was already handled.

Both keys are now pinned to the two services above:

```
gcloud services api-keys update <uid> --project=plenary-cat-507505-c8 \
  --api-target=service=places.googleapis.com \
  --api-target=service=static-maps-backend.googleapis.com
```

Confirmed after the change: autocomplete 200 with five suggestions, details 200
with coordinates, the static map 200 as a real PNG, and Geocoding now
`REQUEST_DENIED — This API key is not authorized to use this service or API`.
That last line is the one that proves the narrowing took; the first three prove
it took nothing away.

### Still open: no IP restriction

The keys remain callable from anywhere. Pinning one to the droplet's egress IP
(`206.189.133.47`) is the right next step and was deliberately not done here,
because **it is not known which of the two keys production holds**. Pinning the
wrong one fails every diner's address silently — `app/chat/places.py` is built to
swallow exactly that kind of refusal and hand back the verbatim address, so the
symptom is not an error, it is a slow drift back to Phase A behaviour with
`nokvo_address_verification_retries_total` as the only witness.

The order that closes it: identify prod's key, pin that one to the droplet,
leave the other unrestricted for local development.

### Why this is worth a section at all

An unrestricted key with billing attached is not a bug until it leaks, and this
one is genuinely hard to leak — `frontend/lib/api.ts:1339` proxies the static map
through our own backend, and `app/api/places.py` does the same for autocomplete,
both specifically so the key never reaches a browser. That care is exactly what
makes the key's own permissions easy to stop thinking about. The proxy controls
who can *ask*; the key restriction controls what the credential can *do* if it
ever gets out. They are different defences and only one of them was in place.

---

## 149. The front door learned to recommend, and still remembers nobody (2026-09-19)

§65 made NOKVO's own number a greeting and two links. It is now a recommender:
share a pin, or say what you want, and it names kitchens within 5 km with a
`wa.me` link into each one's own WhatsApp.

Almost none of it is new. `/dine` already had every part:

| What | Where | Was already |
| --- | --- | --- |
| sentence → `Craving` | `app/discovery/query.py` | mechanical, no model |
| craving + pin → kitchens | `app/api/discovery.py:find_places` | fail-open, bounded |
| pin alone → kitchens | `app/discovery/market.py:market` | tiered, rotated, radius-bound |
| history → preferences | `app/taste/graph.py:profile_for` | consent-gated |

`app/platform_bot/recommend.py` chooses between two of those retrievals and
reorders the result. ⚠️ IT INVENTS NO SCORE. Each of those modules documents a
rule it exists to protect — the radius rule, constraints filtering rather than
scoring, tier-on-facts-rotate-inside-the-tier — and a second ranking written
next to them would quietly become a competing answer to the same question.

### The pin rides in the reply ids

The number still writes nothing, and keeping that was the whole difficulty. A
recommendation needs two facts and WhatsApp delivers them in two messages: text
carries no location, a location carries no text. A bot that stores neither has
forgotten the craving by the time the pin lands.

So the coordinates go out in the reply ids of the follow-up list:

```
nokvo:rec:12.97160:77.61690:biryani
```

Tapping a row is a complete request — pin and craving in one id — answered
without anything having been stored. The pin lives exactly as long as the
message it is printed on, which is the shortest life a copy of somebody's
location can have while still being useful twice.

⚠️ AND IT COSTS SOMETHING, SAID PLAINLY. A craving TYPED after a pin cannot be
paired with it, so that path re-asks, and on a phone that reads as a nag. The
list makes the tap the common path; it does not make the typed path good. A
few minutes of stored pin would fix it and would also be the first thing this
number ever remembered about anyone — which is a decision, not a patch.

### Four choices, made deliberately

**The craving is parsed, not inferred.** `query.py` refuses a model call twice
on cost (README §2, §32) and the front door inherits that. A sentence `parse()`
cannot read comes back empty and the diner is asked what they want — which is
what a model would do when it guessed wrong, only silently and for money.

**The handoff is `wa.me`, and the diner sends the first message.** A
restaurant's 24-hour window opens on a message the DINER sent. One sent on
their behalf would not open it, and would be NOKVO speaking inside a
conversation the diner believes is theirs.

**The greeting's third button is spent.** "Near me" took the last of Meta's
three slots. A fourth is no longer something that can be added, only something
that replaces one of these, and `test_there_are_exactly_three_buttons_and_they_fit`
is where that gets discovered.

**`platform_radius_km = 5.0`, separate from `discovery_radius_km`.** The web
value tightens to 2.0 as coverage grows (§64); this one is a different bargain.
A diner here has spent a message and handed over a live pin, so an empty reply
costs them more than a slightly wider one does.

### Two things found on the way

**The taste consent asked in WhatsApp is the MARKETING one.**
`app/marketing/consent.py` is wired into the chat flow;
`app/taste/consent.py` — the cross-restaurant gate `profile_for` actually
reads — is wired only into `app/api/diner.py`, the web history page. So
personalisation here is live but mostly dormant: it works for diners who
granted it on the web and is correctly invisible to everyone else. ⚠️ THE GATE
IS NOT BYPASSED TO WAKE IT UP. `profile_for` is called with
`PLATFORM_SCOPE = 0`, an id no row can hold, so a consented diner gets their
whole profile and an un-consented one matches zero edges — the right answer to
"what may the front door know about you", reached without weakening RULE 1.

**Demo listings had to be excluded here specifically.** Neither `find_places`
nor `market` filters `is_demo`; they carry it and let the caller decide, which
is right — on the web a seeded card is a populated marketplace. Here the card
is a `wa.me` link, and `app/models/restaurant.py` calls this a correctness
requirement rather than bookkeeping: *"a demo listing presented to a diner as a
real business is a restaurant that cannot fill the order."*

| | |
| --- | --- |
| The recommender | `app/platform_bot/recommend.py` |
| The dispatch | `app/platform_bot/handler.py` — `replies_for` |
| The words | `app/platform_bot/copy.py` |
| Location button | `app/channels/payloads.py` — `location_request` |
| The call site | `app/api/webhooks.py` — passes the whole message now |
| Tests | `tests/platform_bot/test_recommend.py` (37) |

3,881 backend tests pass.

### Still open

Nothing on this number has been exercised against a real pin yet — the tests
cover the logic and the fixtures, not Meta's `location_request_message` on a
real handset. The first real test is a pin sent to +1 555-197-4355.
---

## 150. The diner who sent a photo and was never spoken to again (2026-09-19)

A diner went quiet mid-order on 2026-09-16 and stayed quiet for three days,
while every other diner on the same number was served normally. Reported as
"whenever that number texts, it's not even replying back".

### Two faults, and only one of them was the one being reported

**`bot_enabled` was False.** The console kill switch had been flipped by hand
five times in three days — off at 00:24 IST on the 16th, on for three hours on
the 17th, off again since. While off, `handle_inbound` stops at the gate and
`continue`s without composing anything: 54 inbound messages were ignored in the
24 hours before this was found. `app/diagnose.py bot` names this in one line,
and its audit-log section is what dated the toggles.

That is restaurant-wide and was NOT the reported symptom, which persisted while
the bot was demonstrably on and serving others. It masked the real one.

**`app/api/webhooks.py` dropped anything it could not read.**

```python
text = typed
if not text:
    log.info("ignoring unsupported message type %r ...")
    continue        # no reply, no claim, no trace
```

`message_text` reads three shapes — `text`, `button`, `interactive`. Every
other type returns None: **image, location, video, document, sticker,
contacts**. Those messages got no answer at all.

⚠️ AND THE DINER'S RETRIES TOOK THE IDENTICAL PATH, FOREVER. Nothing about
their state changed, so there was no version of "try again" that could have
worked. This is the part that turns a missing reply into a permanent one.

### Why a pin, specifically

The bot asks "where should we deliver this?" and a diner answers with their
WhatsApp location — a better answer than the one requested, since it carries
real coordinates instead of a sentence that has to be geocoded. `location`
returned None, and they were never spoken to again.

### What changed

Any type not in `_NO_REPLY_TYPES` now gets a sentence. ⚠️ THE DEFAULT IS TO
SPEAK, so a type Meta adds later fails towards answering rather than back into
this. `reaction` and `system` stay silent on purpose — a reaction is an emoji
on a message already answered, and a bot that argues back when thumbs-upped is
worse than one that says nothing.

⚠️ ONE SENTENCE PER DINER PER ENVELOPE. An album arrives as several `image`
messages in ONE envelope and the idempotency guard cannot collapse them — they
are genuinely different messages with different ids — so four apologies would
go out for one action.

A pin sent while `await_address` is set gets its own sentence, because the
generic "I can only read typed messages" reads as not having noticed what the
diner did.

| | |
| --- | --- |
| The fix | `app/api/webhooks.py` — `UNREADABLE_REPLY`, `_NO_REPLY_TYPES` |
| Tests | `tests/cart/test_unreadable_messages.py` (11) |

3,892 backend tests pass.

### Still open

**A pin is still not an address.** It is now acknowledged rather than ignored,
but the diner is asked to type it out. Accepting it properly collides with the
invariant `AddressNavigation.from_text` documents — *"A GOOGLE-VERIFIED PICK IS
NOW REQUIRED"*, every order carries a geocoded address — because a raw pin has
coordinates and no verified text. Reverse-geocoding it would satisfy the
invariant exactly, and needs the Geocoding API re-added to the Maps key that
§148 narrowed the same day.

**Nothing told anyone.** 54 ignored messages, three days, and the only way to
find out was for a person to ask. The switch's purpose is silence, so silence
is correct — but silence with no operator signal means a mis-tap costs days. A
console banner while `bot_enabled` is off, and an alert on ignored-message
volume, would have caught this on the first night.
