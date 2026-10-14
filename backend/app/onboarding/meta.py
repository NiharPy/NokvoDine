"""Direct-to-Meta onboarding — Embedded Signup.

Replaces the Gupshup partner flow. The shape is genuinely different, and the
difference is why this does not implement the old `OnboardingProvider` ABC:
that interface was drawn around Gupshup, where NOKVO creates a per-tenant *app*
and mints a *signup link*. Meta has neither. There is no per-tenant app, and
the signup is a JS SDK flow in the restaurant's browser that hands back a
short-lived `code`. Contorting one interface to cover both would have meant a
`create_tenant_app` that creates nothing and a `signup_link` that returns a
constant.

THE FLOW, and the order is load-bearing:

  1. The console runs Embedded Signup. Meta returns `code`, `waba_id` and
     `phone_number_id` to the browser.
  2. `exchange_code()` turns that code into a business access token. This is
     the only step with no Gupshup analogue.
  3. `register_phone()` — POST /{phone-number-id}/register with a 6-digit PIN.
     Until this runs the number cannot send.
  4. `ensure_subscription()` — POST /{waba-id}/subscribed_apps, then READ IT
     BACK and assert NOKVO is in the list.

STEP 4 IS THE ONE THAT SILENTLY FAILS. On 2026-08-16 webhooks went nowhere for
hours because the WABA was subscribed to Meta's own `WA DevX Webhook Events 1P
App` rather than to NOKVO Dine — every dashboard showed a callback URL saved,
and none of them showed that it was not ours. A POST returning
`{"success": true}` means "we accepted your request", which is a different
claim from "deliveries will arrive at your URL". The only evidence that would
have caught it is the list `_subscribed_app_ids()` reads.

That read-back compares against `settings.whatsapp_app_id` rather than a
hard-coded constant, because the test app and the production app are different
numbers and an assertion against the wrong one passes while inbound messages go
nowhere — the same trap, one level down.

NO DATABASE IN HERE. This talks to Graph and returns plain data;
`service.py` owns every write and every event row. That split is what keeps
this testable without a database and the state machine testable without a
network.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

import httpx

from app.channels.meta import GRAPH_VERSION
from app.core.config import settings
from app.onboarding.provider import OnboardingError, ProviderState

log = logging.getLogger("nokvo.onboarding.meta")

GRAPH_BASE = "https://graph.facebook.com"

# What we ask for when reading a WABA's numbers. Requested explicitly rather
# than relying on Graph's defaults, which differ by version and have silently
# dropped fields before.
PHONE_FIELDS = (
    "id,display_phone_number,verified_name,quality_rating,"
    "code_verification_status,platform_type"
)
WABA_FIELDS = "id,name,business_verification_status,status,on_behalf_of_business_info"


@dataclass(frozen=True, slots=True)
class TokenGrant:
    """What a signup token actually carries, as Meta describes it.

    Everything in here is DERIVED from `debug_token` rather than read off the
    browser, which is the distinction the whole module turns on.

    `user_id` is the app-scoped id of the person who completed the popup — the
    restaurant owner, since they are the one who signed in. It is the same
    namespace `app/identity/facebook.py` reads, because it is the same Meta
    app, and that is what lets the owner sign into the console afterwards with
    the account they just used. Empty for a token with no user behind it: an
    app or system-user token authorises things without being anybody.
    """

    app_id: str
    user_id: str
    waba_ids: frozenset[str]


class MetaOnboardingProvider:
    name = "meta_cloud"

    def __init__(self, *, timeout: float = 15.0, graph_version: str = GRAPH_VERSION):
        self._timeout = timeout
        self._version = graph_version

    @property
    def configured(self) -> bool:
        """Whether Embedded Signup can run at all.

        Deliberately NOT a check on permission level. Whether
        `whatsapp_business_management` is Advanced decides whether Meta will
        honour a call made on behalf of another business — and that answer
        belongs to Meta, arriving as a 403 with a reason, not to a flag here
        guessing on Meta's behalf. A hard-coded refusal is what the previous
        version of this module did, and it would keep refusing for as long as
        somebody forgot to delete it.
        """
        return bool(settings.whatsapp_app_id and settings.whatsapp_app_secret)

    def _url(self, path: str) -> str:
        return f"{GRAPH_BASE}/{self._version}/{path.lstrip('/')}"

    async def _request(
        self,
        method: str,
        path: str,
        *,
        token: str | None = None,
        params: dict | None = None,
        json: dict | None = None,
        data: dict | None = None,
        files: dict | None = None,
    ) -> dict:
        """One place where Graph errors become `OnboardingError`.

        The transient/permanent split matches `app/channels/meta.py`: a
        transport failure is never permanent because nothing refused the
        request, while a 4xx that is not 429 will fail identically on retry.
        Graph also self-declares with `error.is_transient`, and that is trusted
        over the status code when present — it is the only signal that
        distinguishes an overloaded Graph from a genuinely bad request.

        `data`/`files` exist for exactly one endpoint. Updating a Flow's JSON is
        `POST /<FLOW_ID>/assets` and Meta requires the document as multipart
        form-data — "the file must be attached as form-data", in their words —
        so it cannot go through the `json` path like everything else here.
        """
        if not self.configured:
            raise OnboardingError(
                "Embedded Signup needs WHATSAPP_APP_ID and WHATSAPP_APP_SECRET",
                permanent=True,
            )

        headers = {"Authorization": f"Bearer {token}"} if token else {}
        try:
            async with httpx.AsyncClient(timeout=self._timeout) as client:
                response = await client.request(
                    method,
                    self._url(path),
                    headers=headers,
                    params=params,
                    json=json,
                    data=data,
                    files=files,
                )
        except httpx.HTTPError as exc:
            raise OnboardingError(f"graph unreachable: {exc}", permanent=False) from exc

        if response.status_code == 200:
            try:
                return response.json()
            except ValueError as exc:
                raise OnboardingError(
                    f"graph returned non-JSON for {path}: {response.text[:200]}",
                    permanent=False,
                ) from exc

        detail = response.text[:300]
        error = {}
        try:
            error = (response.json() or {}).get("error") or {}
        except ValueError:
            pass

        if error.get("is_transient"):
            permanent = False
        else:
            permanent = 400 <= response.status_code < 500 and response.status_code != 429

        message = error.get("message") or detail
        raise OnboardingError(
            f"graph {method} {path} failed HTTP {response.status_code}: {message}",
            permanent=permanent,
        )

    # --------------------------------------------------------- 1. code -> token
    async def exchange_code(self, code: str) -> str:
        """Trade the Embedded Signup `code` for a business access token.

        A GET, not a POST — Meta's Access Token API is documented as
        `GET /oauth/access_token` with the app id, app secret and code as query
        parameters. There is no `grant_type` and no `redirect_uri` in this
        flow, unlike ordinary Facebook Login.

        The app secret goes on the query string because that is the documented
        contract; it is TLS-encrypted in transit, but it does mean this URL must
        never be logged. Nothing here logs the request.
        """
        if not code:
            raise OnboardingError("no signup code supplied", permanent=True)

        data = await self._request(
            "GET",
            "oauth/access_token",
            params={
                "client_id": settings.whatsapp_app_id,
                "client_secret": settings.whatsapp_app_secret,
                "code": code,
            },
        )
        token = data.get("access_token") or ""
        if not token:
            # Loud rather than returning "". A silent empty token would be
            # stored, encrypted, and only discovered when the first diner
            # message failed to send.
            raise OnboardingError(
                f"code exchange returned no access_token (keys: {sorted(data)})",
                permanent=True,
            )
        return token

    # ------------------------------------------------- 1b. what did they grant?
    async def inspect_token(self, token: str) -> TokenGrant:
        """Ask Meta what this token is and who it belongs to.

        THE BROWSER IS NOT EVIDENCE. Embedded Signup hands the console a
        `waba_id` alongside the code, and taking it at face value is a
        confused-deputy hole: a signed-in restaurant could post somebody else's
        WABA id and have NOKVO attach, subscribe to, and send from a business
        it was never granted. The console is not the attacker here — but it is
        the wrong place to establish this, because the claim originates on a
        machine the diner's restaurant controls.

        `debug_token` is the server-side answer. `granular_scopes` lists, per
        permission, the exact asset ids the customer consented to, so the WABA
        is DERIVED from the grant rather than asserted alongside it — and
        `user_id` names the person who consented, in the same reply.

        SPLIT OUT OF `resolve_waba` so that one Graph call answers both
        questions onboarding needs — which WABA was granted, and who granted
        it. Since 2026-08-27 the second is what provisions the owner's console
        account, so calling `debug_token` twice to learn two facts it already
        returned together would be a wasted round trip inside a flow a rep is
        watching a spinner for.

        The validity and app-id checks live here rather than in the caller
        because they are properties of the TOKEN, not of what anyone wants from
        it. Everything downstream may then assume both.
        """
        data = await self._request(
            "GET",
            "debug_token",
            params={
                "input_token": token,
                # App-token form: `{app-id}|{app-secret}`, not a bearer header.
                "access_token": (
                    f"{settings.whatsapp_app_id}|{settings.whatsapp_app_secret}"
                ),
            },
        )
        info = data.get("data") or {}

        if not info.get("is_valid"):
            raise OnboardingError("Meta reports this token is not valid", permanent=True)

        # A token minted for a different app must never be stored.
        if str(info.get("app_id") or "") != str(settings.whatsapp_app_id):
            raise OnboardingError(
                f"token belongs to app {info.get('app_id')!r}, not ours",
                permanent=True,
            )

        granted: set[str] = set()
        for entry in info.get("granular_scopes") or []:
            if (entry or {}).get("scope") == "whatsapp_business_management":
                granted.update(str(t) for t in entry.get("target_ids") or [])

        return TokenGrant(
            app_id=str(info.get("app_id") or ""),
            user_id=str(info.get("user_id") or ""),
            waba_ids=frozenset(granted),
        )

    def select_waba(self, grant: TokenGrant, hint: str | None = None) -> str:
        """Pick the one WABA this signup is about, or refuse and say why.

        `hint` may narrow, never introduce: it disambiguates a merchant holding
        several WABAs, and is refused outright if it names one the grant does
        not cover.

        The empty case is also the Standard-vs-Advanced signal. Without
        Advanced `whatsapp_business_management`, a customer's WABA never appears
        in `target_ids` at all — so this refuses with the permission named,
        which is a far more legible failure than the opaque `(#200)` that would
        otherwise arrive three calls later.

        Pure, and separate from the call above, so these rules can be read and
        tested without a network in the picture.
        """
        granted = grant.waba_ids

        if not granted:
            raise OnboardingError(
                "this grant carries no WhatsApp Business Account. NOKVO needs "
                "ADVANCED whatsapp_business_management to manage a customer's "
                "WABA — Standard access only covers WABAs NOKVO's own business "
                "owns, and a customer's never appears in the grant.",
                permanent=True,
            )

        if hint is not None:
            if str(hint) not in granted:
                raise OnboardingError(
                    f"WABA {hint} was not granted by this signup "
                    f"(granted: {sorted(granted)})",
                    permanent=True,
                )
            return str(hint)

        if len(granted) > 1:
            # Picking silently would connect the wrong business, and the unique
            # constraint on phone_number_id would then block the right one.
            raise OnboardingError(
                f"this signup granted {len(granted)} WABAs {sorted(granted)}; "
                "the console must say which one",
                permanent=True,
            )
        return next(iter(granted))

    async def resolve_waba(self, token: str, *, hint: str | None = None) -> str:
        """Which WABA this token actually carries authority over.

        The two halves are `inspect_token` and `select_waba`, and the reasoning
        lives with each. This composes them for a caller that wants the WABA
        and nothing else; onboarding calls them separately, so that one
        `debug_token` round trip also tells it who the owner is.
        """
        return self.select_waba(await self.inspect_token(token), hint)

    # ------------------------------------------------ 1b. the login template
    async def find_template(
        self, waba_id: str, token: str, name: str
    ) -> dict | None:
        """The named template on this WABA, or None. Never raises for absence.

        Filtered server-side by name: a busy WABA carries dozens of templates
        and paging through them to find one is a round trip per page for an
        answer Graph will give directly.
        """
        found = await self._request(
            "GET",
            f"{waba_id}/message_templates",
            token=token,
            params={"name": name, "fields": "name,status,category,language"},
        )
        for row in found.get("data") or []:
            if row.get("name") == name:
                return row
        return None

    async def ensure_login_template(
        self, waba_id: str, token: str, name: str, language: str = "en_US"
    ) -> str:
        """Create the sign-in template on this WABA if absent. Returns its status.

        WHY THIS IS ALLOWED TO EXIST. `app/channels/payloads.py` says of the
        login template that "nothing in code can create that", and until
        2026-08-28 that was true of the only sender NOKVO had. It stopped being
        true the moment sign-in had to fall back to the restaurant's own WABA
        (`app/identity/sender.py`), because a template is a WABA-scoped asset —
        Meta's own words — and cannot be shared between accounts. One sender
        per restaurant means one template per restaurant, and 300 of those are
        not something a human is going to click through.

        AUTHENTICATION IS THE CATEGORY THAT MAKES THIS PRACTICAL. Meta reviews
        marketing and utility templates by hand; authentication templates built
        from the fixed shape below carry no free text to review and come back
        APPROVED without a human in the loop. The caller still checks the
        status it gets back rather than assuming — see README §2 on reading a
        write back, and the currency incident on 2026-08-27 for what assuming
        costs.

        IDEMPOTENT, because it runs on a sign-in path that a person may retry.
        An existing template is reported, not recreated: Graph answers a
        duplicate name with a 400 that would otherwise abort a sign-in for a
        template that was already there and already working.
        """
        existing = await self.find_template(waba_id, token, name)
        if existing is not None:
            return str(existing.get("status") or "UNKNOWN").upper()

        created = await self._request(
            "POST",
            f"{waba_id}/message_templates",
            token=token,
            json={
                "name": name,
                "language": language,
                "category": "AUTHENTICATION",
                # Meta drops an undelivered authentication message after this
                # rather than delivering a code that expired while queued. Kept
                # in step with `identity/whatsapp.py:CODE_TTL` — a code that
                # arrives after it stops working is worse than one that never
                # arrives, because the owner blames themselves for it.
                "message_send_ttl_seconds": 600,
                "components": [
                    # No body text of our own: the authentication category has a
                    # fixed, localised body that Meta supplies and renders in
                    # the recipient's own language. Supplying our own English
                    # sentence would be worse for every owner who does not read
                    # English, and would put the template into human review.
                    {"type": "BODY", "add_security_recommendation": True},
                    {"type": "FOOTER", "code_expiration_minutes": 10},
                    {
                        "type": "BUTTONS",
                        "buttons": [
                            # COPY_CODE, not one-tap. One-tap autofill needs the
                            # Android package name and signing hash of an app
                            # NOKVO does not ship — the console is a web page.
                            {
                                "type": "OTP",
                                "otp_type": "COPY_CODE",
                                "text": "Copy code",
                            }
                        ],
                    },
                ],
            },
        )
        status = str(created.get("status") or "UNKNOWN").upper()
        log.info(
            "created login template %r on waba %s: %s", name, waba_id, status
        )
        return status

    # ------------------------------------------ 1b-ii. marketing templates
    async def ensure_marketing_template(
        self, waba_id: str, token: str, shape, language: str = "en"
    ) -> tuple[str, str | None]:
        """Submit one marketing shape if absent. Returns (status, reason).

        ⚠️ **THIS ONE GOES TO A HUMAN, AND `ensure_login_template` DOES NOT.**
        That method's docstring says why authentication is the category that
        makes automatic creation practical: a fixed shape with no free text
        comes back APPROVED with nobody in the loop. Marketing is reviewed, so
        the honest return here is PENDING — and every caller has to treat
        "submitted" and "sendable" as different facts.

        ⚠️ IDEMPOTENT, for the same reason its sibling is. An existing template
        is REPORTED, not recreated: Graph answers a duplicate name with a 400,
        and a 400 on a retry would read as a broken submission rather than as
        one that already succeeded.

        ⚠️ AND THE STATUS IS READ BACK RATHER THAN ASSUMED. README §2 on
        reading a write back, and the 2026-08-27 currency incident for what
        assuming costs. A creation that returns REJECTED immediately — Meta
        does reject some submissions synchronously — must not be recorded as
        PENDING and waited on forever.
        """
        from app.marketing.templates import creation_payload

        existing = await self.find_template(waba_id, token, shape.template_name)
        if existing is not None:
            return (
                str(existing.get("status") or "UNKNOWN").upper(),
                existing.get("rejected_reason"),
            )

        created = await self._request(
            "POST",
            f"{waba_id}/message_templates",
            token=token,
            json=creation_payload(shape, language),
        )
        status = str(created.get("status") or "PENDING").upper()
        log.info(
            "submitted marketing template %r on waba %s: %s",
            shape.template_name,
            waba_id,
            status,
        )
        return status, created.get("rejected_reason")

    async def template_status(
        self, waba_id: str, token: str, name: str
    ) -> tuple[str, str | None]:
        """Meta's current word on one template. ("MISSING", None) if it is gone.

        ⚠️ A TEMPLATE THAT WAS APPROVED CAN STOP BEING APPROVED. Meta pauses a
        template whose recipients report it and disables one that keeps being
        reported, and it does not tell us at the moment it happens — the first
        signal is a send that fails. That is why this exists as a poll rather
        than the status being written once at submission and trusted forever.
        """
        found = await self.find_template(waba_id, token, name)
        if found is None:
            return "MISSING", None
        return (
            str(found.get("status") or "UNKNOWN").upper(),
            found.get("rejected_reason"),
        )

    # ------------------------------------------------- 1c. the order flow
    #
    # WHY THIS EXISTS. `whatsapp_accounts.cart_flow_id` was set by hand exactly
    # once, on restaurant 1, which is why 97 and 98 were null and why the flow
    # reached nobody. A per-tenant asset that only a human can create is a
    # per-tenant asset that will not exist.

    async def find_flow(self, waba_id: str, token: str, name: str) -> dict | None:
        """The named flow on this WABA, or None. Never raises for absence.

        Listed rather than filtered, because `/flows` takes no name filter. A
        WABA holds a handful of flows, not a page of them.
        """
        found = await self._request(
            "GET",
            f"{waba_id}/flows",
            token=token,
            params={"fields": "id,name,status,validation_errors"},
        )
        for row in found.get("data") or []:
            if row.get("name") == name:
                return row
        return None

    async def ensure_order_flow(
        self,
        waba_id: str,
        token: str,
        name: str,
        flow_json: dict,
        *,
        endpoint_uri: str | None = None,
    ) -> dict:
        """Create or update NOKVO's order flow on this WABA. Returns its state.

        Returns `{"id", "status", "validation_errors"}`. THE CALLER MUST READ
        `validation_errors` — Meta accepts the request and reports the problem
        in the body rather than failing it, so a flow with a broken layout is a
        200 that silently never renders. Same trap as the subscription read-back
        in README §2.

        IDEMPOTENT, and asymmetric because Meta is. A flow is created with its
        JSON inline (`POST /<WABA>/flows` has taken `flow_json` since January
        2025), but an existing one is updated through `POST /<FLOW_ID>/assets`
        as multipart form-data, which is the only documented way to replace a
        flow's JSON.

        ⚠️ **THREE OUTCOMES, NOT TWO: CREATED, UPDATED, OR ADOPTED.** A DRAFT
        carrying `name` is updated in place; a PUBLISHED one is returned
        untouched, because the name IS the version and there is therefore
        nothing to change about it. See the branch below for what refusing that
        third case cost.

        NOT PUBLISHED HERE. Publishing is one-way — Meta's own words are that a
        published flow "cannot be deleted or updated afterwards" — and it needs
        a verified business and healthy messaging quality that are not this
        function's to assert. `publish_flow` below is separate and deliberate.

        ⚠️ `endpoint_uri` IS PASSED ONLY FOR THE FLOW THAT HAS ONE. The cart
        and the customize flow are static by design (§44) and sending it for
        them would attach an endpoint contract nothing implements. The order
        tracker is the exception — README §60 — and it does not work without
        it: Meta validates a `data_api_version` against a registered endpoint
        and refuses the JSON otherwise.
        """
        import json as _json

        existing = await self.find_flow(waba_id, token, name)

        if existing is None:
            created = await self._request(
                "POST",
                f"{waba_id}/flows",
                token=token,
                json={
                    "name": name,
                    "categories": ["OTHER"],
                    "flow_json": _json.dumps(flow_json),
                    **({"endpoint_uri": endpoint_uri} if endpoint_uri else {}),
                },
            )
            flow_id = str(created.get("id") or "")
            errors = created.get("validation_errors") or []
            log.info(
                "created order flow %r on waba %s: id=%s errors=%d",
                name, waba_id, flow_id, len(errors),
            )
            return {"id": flow_id, "status": "DRAFT", "validation_errors": errors}

        flow_id = str(existing.get("id") or "")
        status = str(existing.get("status") or "").upper()

        # ⚠️ **ADOPTION TURNS ON THE JSON, NOT ON THE PUBLISH STATUS (§237).**
        # This asked `status == "PUBLISHED"` and fell through to an UPDATE for
        # anything else — and a second restaurant onboarded onto a WABA that
        # already holds our flows is exactly "anything else". Restaurant 18 on
        # 2026-10-14: the same number, so the same WABA, where every flow
        # already existed under our current name. All four provisioners took the
        # update path and Meta refused each one —
        #
        #     POST 1664840652026418/assets failed HTTP 400: Updating attempt
        #     failed
        #
        # — so every column stayed NULL and the tenant got nothing. The second
        # restaurant on an existing WABA had never worked, which is the normal
        # case for a re-onboarding and for any business that already has our
        # flows.
        #
        # The right question is the one the repository's own rule answers: the
        # NAME IS THE VERSION, so a flow bearing our current name has, by
        # construction, the JSON we build — there is nothing to update and
        # publish status is beside the point. Compare the JSON and adopt on a
        # match, whatever state Meta has it in.
        matches = None
        if flow_json:
            try:
                held = await self.published_flow_json(flow_id, token)
                matches = None if held is None else held == flow_json
            except Exception as exc:  # noqa: BLE001 — unreadable is not differs
                log.warning(
                    "could not read published JSON for flow %s (%s)",
                    flow_id, exc,
                )
        if status == "PUBLISHED" or matches is not False:
            # ⚠️ **ADOPTED, NOT REFUSED — AND THE REFUSAL TOOK EVERY FLOW ON THE
            # ONLY LIVE TENANT OUT OF SERVICE (§223).**
            #
            # Refusing to EDIT a published Flow is right, and nothing below
            # edits one. An edit returns it to DRAFT — Meta's Lifecycle page:
            # "After that, the Flow returns to the 'Draft' state" — and a DRAFT
            # renders only to numbers holding a role on the app (§44). This
            # function is reached by the hourly reconciler, so an edit here
            # would take every tenant's checkout out of service until somebody
            # noticed and republished. (The older reason, that Meta "rejects
            # the update anyway", is stale: editing a published Flow is
            # documented. Checked 2026-10-04.)
            #
            # ⚠️ **WHAT WAS WRONG IS THAT IT ALSO REFUSED TO RETURN THE ID.**
            # Every caller stores what this returns and every caller catches
            # this exception into a `log.warning` — so a `raise` here does not
            # protect a published Flow, it just leaves the COLUMN null. And a
            # null column is not a degraded rung, it is no rung: `offer()`
            # reports `not_provisioned` and the tenant falls to the chat path
            # forever, because the next tick asks the same question and gets
            # the same refusal. Permanent by construction.
            #
            # ⚠️ **MEASURED, NOT REASONED.** Restaurant 15 on 2026-10-11, the
            # only tenant in production. `diagnose flow-published` listed
            # `NOKVO Dine order`, `NOKVO Dine customize`, `NOKVO Dine
            # tracking`, `NOKVO Dine order v2.1` and `NOKVO Dine order v3.5` —
            # every name the code asks for — all PUBLISHED on the WABA, while
            # `flows status` showed all five columns NULL. The one flow that
            # worked was `NOKVO Dine table v2`, the only one the reconciler had
            # created ITSELF as a draft, so the column was written before
            # anyone published it. Six flows provisioned, one usable.
            #
            # ⚠️ **AND A NAME MATCH IS NOT A GUESS, BECAUSE THE NAME IS THE
            # VERSION.** That rule is stated on every `NAME` constant in
            # `app/chat/`: changed JSON means a new name, because a published
            # Flow cannot be corrected in place. So a PUBLISHED Flow carrying
            # exactly the name we just asked for IS the Flow that name refers
            # to, already live and needing nothing done to it. Recording its id
            # costs no Graph call and changes nothing on Meta's side.
            #
            # Reaching this line at all means we LOST the id of a live Flow —
            # each `_provision_*` returns early when its stored id still
            # carries the current name. So this is recovery, and it is the only
            # route back. `diagnose flow-published` remains how JSON drift
            # between a published object and `flow_json()` is found; it is a
            # different question from whether we know the object's id.
            # ⚠️ **VERIFIED BEFORE ADOPTED, AND §223 TOOK THAT ON TRUST
            # (§225).** The argument for adoption was that the name IS the
            # version, so a PUBLISHED flow bearing the name we just asked for
            # must be the flow that name refers to. The rule is real and
            # nothing enforces it: within hours of adopting, restaurant 15's
            # static cart flow — `cart_flow_id`, which NO switch gates, the
            # rung below v2 in §103's checkout ladder — was sending a published
            # object whose JSON is not what this code builds, where a NULL
            # column had correctly been falling through to the button cart.
            #
            # A null column is the right answer for a flow that cannot work.
            # That is what `_flow_skipped("cart", "not_provisioned")` means and
            # it is why the ladder has rungs. Adoption is only an improvement
            # where the published object IS what this code builds.
            # ⚠️ A DRIFTED **PUBLISHED** FLOW IS STILL REFUSED (§225). What
            # §237 widened is which states may be adopted, not whether a flow
            # whose JSON disagrees with the code may be. A drifted DRAFT falls
            # through to the update below, which is what that path is for.
            if matches is False and status == "PUBLISHED":
                # ⚠️ RAISED, WHICH LEAVES THE COLUMN NULL — the behaviour §223
                # removed, restored for the one case that actually warranted
                # it. A published flow cannot be corrected in place, because
                # the edit that would fix it returns it to DRAFT (§224), so the
                # remedy is a NEW object: bump `NAME`, let the reconciler mint
                # it, publish deliberately.
                raise OnboardingError(
                    f"flow {flow_id} is PUBLISHED as {name!r} but its JSON is "
                    "not what this code builds, so it is not safe to adopt — "
                    "bump NAME to mint a replacement and publish that. "
                    "`diagnose flow-published` shows the difference.",
                    permanent=True,
                )
            log.warning(
                "adopting %s flow %s named %r on waba %s — it already carries "
                "this name here; JSON %s; not edited",
                status or "UNKNOWN", flow_id, name, waba_id,
                "verified" if matches else
                ("UNREADABLE" if matches is None else "DIFFERS"),
            )
            return {
                "id": flow_id,
                "status": status,
                "validation_errors": existing.get("validation_errors") or [],
            }

        updated = await self._request(
            "POST",
            f"{flow_id}/assets",
            token=token,
            data={"name": "flow.json", "asset_type": "FLOW_JSON"},
            files={
                "file": (
                    "flow.json",
                    _json.dumps(flow_json).encode(),
                    "application/json",
                )
            },
        )
        errors = updated.get("validation_errors") or []
        log.info(
            "updated order flow %s on waba %s: errors=%d",
            flow_id, waba_id, len(errors),
        )
        return {"id": flow_id, "status": status, "validation_errors": errors}

    async def publish_flow(self, flow_id: str, token: str) -> bool:
        """Move a draft flow to PUBLISHED. One way — see `ensure_order_flow`.

        Separate from provisioning on purpose. A draft flow reaches only people
        holding a role on the app, which is exactly what you want while it is
        being tested, and publishing is the irreversible step that ends that.

        ⚠️ **IT USED TO RETURN A BARE BOOL AND THE REASON WAS THROWN AWAY
        (§234).** Restaurant 17's three endpoint-backed flows came back DRAFT on
        2026-10-14 and the only record was §229's "Meta refused to publish" —
        true, unactionable, and identical for every cause. Working out WHY took
        an experiment: publish the same three again fifteen minutes later, with
        no code change, and they succeed. Meta health-checks a data-exchange
        endpoint asynchronously and will not publish until it has; a static flow
        has no endpoint and publishes first time.
        #
        That answer should have been readable, not deduced. `_request` raises
        `OnboardingError` carrying Meta's own words for a 4xx, so the caller now
        sees them — and a 200 that simply is not `success` gets the body, which
        is the shape §2 warns about and this endpoint may yet use.
        """
        result = await self._request("POST", f"{flow_id}/publish", token=token)
        if result.get("success"):
            return True
        # ⚠️ RAISED, NOT RETURNED FALSE. The caller logs the message; a bool
        # cannot carry one, and that is the whole defect being fixed.
        raise OnboardingError(
            f"Meta did not publish flow {flow_id}: {result or 'no success flag'}",
            permanent=False,
        )

    async def set_flow_endpoint(
        self, flow_id: str, token: str, endpoint_uri: str
    ) -> bool:
        """Repoint an EXISTING flow's data-exchange endpoint.

        ⚠️ `ensure_order_flow` PASSES `endpoint_uri` ONLY WHEN IT CREATES, so an
        existing flow's endpoint was frozen at whatever it was born with. That
        is how a tracker came to point at a dead ngrok tunnel for weeks, and
        then at a shared token that stopped resolving the moment endpoints
        became per tenant — a flow that exists, validates and cannot be
        answered.

        Safe on a DRAFT. A published flow CAN now be edited — see
        `ensure_order_flow` above, which checked Meta's docs rather than
        trusting the older "cannot be updated" claim — but an edit returns it to
        DRAFT and so stops it reaching diners, which is one more reason to get
        this right before publishing.
        """
        result = await self._request(
            "POST", flow_id, token=token, data={"endpoint_uri": endpoint_uri}
        )
        return bool(result.get("success"))

    async def flow_endpoint_of(self, flow_id: str, token: str) -> str | None:
        """The endpoint Meta currently has registered for this flow."""
        result = await self._request(
            "GET", flow_id, token=token, params={"fields": "endpoint_uri"}
        )
        return result.get("endpoint_uri")

    async def published_flow_json(self, flow_id: str, token: str) -> dict | None:
        """The Flow JSON Meta actually holds for this flow, or None.

        ⚠️ **BECAUSE "THE NAME IS THE VERSION" IS AN INVARIANT NOTHING ENFORCES
        (§225).** Every `NAME` constant in `app/chat/` states the rule — changed
        JSON means a new name — and §223 leaned on it to adopt a PUBLISHED flow
        bearing the name we asked for. Production disproved it the same day:
        `NOKVO Dine order`, `NOKVO Dine order v2.1` and `NOKVO Dine order v3.5`
        all carried their current name and JSON that is not what this code
        builds. An aspiration is not a check.

        ⚠️ TWO CALLS, AND THE SECOND CARRIES NO BEARER. Meta answers
        `/<id>/assets` with a pre-signed CDN `download_url` on a different host,
        and the house rule is that a credential goes to the service it belongs
        to and nowhere else — `app/diagnose.py:_diff_one_flow` reads the same
        pair the same way.

        None means "could not be read", which is NOT the same as "differs" and
        must never be treated as such by a caller deciding whether to adopt.
        """
        import json as _json

        assets = await self._request("GET", f"{flow_id}/assets", token=token)
        url = next(
            (
                item.get("download_url")
                for item in assets.get("data") or []
                if item.get("asset_type") == "FLOW_JSON"
            ),
            None,
        )
        if not url:
            return None
        async with httpx.AsyncClient(timeout=30.0) as http:
            response = await http.get(url)
        if response.status_code != 200:
            return None
        try:
            return _json.loads(response.text)
        except ValueError:
            return None

    async def flow_state_of(
        self, flow_id: str, token: str
    ) -> tuple[str | None, str | None]:
        """`(status, endpoint_uri)` for one flow. One call, both answers.

        ⚠️ **STATUS IS HERE BECAUSE REPOINTING AN ENDPOINT IS AN EDIT (§224).**
        An edit returns a published Flow to DRAFT, so anything about to change a
        flow has to know whether it is live first — and asking in two calls
        invites a caller that asks only the convenient one, which is exactly how
        `_repair_tracking_endpoint` came to demote a live tracker.
        """
        result = await self._request(
            "GET", flow_id, token=token, params={"fields": "status,endpoint_uri"}
        )
        status = result.get("status")
        return (
            str(status).upper() if status else None,
            result.get("endpoint_uri"),
        )

    async def set_business_encryption(
        self, phone_number_id: str, token: str, public_pem: str
    ) -> bool:
        """Register this NUMBER's Flow public key with Meta.

        ⚠️ PER PHONE NUMBER, WHICH IS THE WHOLE POINT. Meta encrypts a Flow's
        data-exchange payload with whatever public key is registered against
        the number the flow was SENT from. `app/flow_keys.py` only ever
        addressed `settings.platform_phone_number_id`, so every restaurant's
        number held nothing and every tracker was undecryptable from the day it
        was provisioned — see README.

        Form-encoded, not JSON: this endpoint takes `business_public_key` as a
        parameter, and a PEM survives it with its newlines intact.
        """
        result = await self._request(
            "POST",
            f"{phone_number_id}/whatsapp_business_encryption",
            token=token,
            data={"business_public_key": public_pem},
        )
        return bool(result.get("success"))

    async def business_encryption(self, phone_number_id: str, token: str) -> dict:
        """What Meta currently holds for this number.

        ⚠️ THE READ-BACK IS THE EVIDENCE, and its absence is how this shipped.
        `signature_status` is `VALID` or `MISMATCH`, and a MISMATCH renders a
        flow unopenable while every other signal looks healthy. Same rule as
        README §2's subscription read-back: calling the setter is not proof.
        """
        result = await self._request(
            "GET", f"{phone_number_id}/whatsapp_business_encryption", token=token
        )
        rows = result.get("data") or [{}]
        return rows[0] if rows else {}

    # ------------------------------------------------------ 2. register number
    async def register_phone(self, phone_number_id: str, token: str, pin: str) -> bool:
        """Register the business phone number for Cloud API sending.

        Until this runs the number exists but cannot send. `pin` becomes the
        number's two-step verification PIN and must be six digits.
        """
        if not (pin.isdigit() and len(pin) == 6):
            raise OnboardingError(
                "registration PIN must be exactly 6 digits", permanent=True
            )

        data = await self._request(
            "POST",
            f"{phone_number_id}/register",
            token=token,
            json={"messaging_product": "whatsapp", "pin": pin},
        )
        return bool(data.get("success"))

    async def deregister_phone(self, phone_number_id: str, token: str) -> bool:
        """Hand the number back. The mirror of `register_phone` above.

        ⚠️ **THIS IS WHAT LETS A DEPARTING RESTAURANT TAKE ITS NUMBER
        ELSEWHERE.** Terms §12.3 promises to disconnect the integration when a
        restaurant leaves; leaving the number registered for Cloud API sending
        on our WABA would keep it ours in the only sense that matters — the
        owner could not onboard it anywhere else, including back here, without
        a support conversation. README §182.

        ⚠️ **AND IT IS NOT THE SAME ACT AS RETIRING THE CONNECTION ROW.**
        `OnboardingService.disconnect` transitions our own record to `retired`
        and keeps it, because that row IS the audit trail of a connection that
        existed. This releases the asset at Meta. One is bookkeeping, the other
        is somebody's phone number.

        Returns False rather than raising when Meta refuses: a number already
        deregistered, or one on a WABA that has itself been removed, is the
        outcome this wanted. The caller logs it and moves on — a restaurant's
        data must not stay alive because a teardown step was already done.
        """
        try:
            data = await self._request(
                "POST",
                f"{phone_number_id}/deregister",
                token=token,
                json={"messaging_product": "whatsapp"},
            )
        except OnboardingError as exc:
            log.warning(
                "deregister refused for phone_number_id %s: %s",
                phone_number_id, exc,
            )
            return False
        return bool(data.get("success"))

    # --------------------------------------------------- 3. subscribe + verify
    async def _subscribed_app_ids(self, waba_id: str, token: str) -> set[str]:
        """Which apps actually receive this WABA's webhooks.

        Response shape is a list of wrappers, not of apps:

            {"data": [{"whatsapp_business_api_data": {"id": ..., "name": ...}}]}

        so the app id is nested one level deeper than it looks.
        """
        data = await self._request(
            "GET", f"{waba_id}/subscribed_apps", token=token
        )
        found: set[str] = set()
        for row in data.get("data") or []:
            app = (row or {}).get("whatsapp_business_api_data") or {}
            if app.get("id"):
                found.add(str(app["id"]))
        return found

    async def ensure_subscription(self, waba_id: str, token: str) -> bool:
        """Subscribe NOKVO to this WABA's webhooks, then prove it took.

        Returns True only when the read-back lists NOKVO. See the module
        docstring — this is the check whose absence cost a day.
        """
        ours = str(settings.whatsapp_app_id)

        if ours in await self._subscribed_app_ids(waba_id, token):
            return True

        await self._request("POST", f"{waba_id}/subscribed_apps", token=token)

        # Re-read rather than trusting the POST's {"success": true}. That means
        # "request accepted", not "deliveries will arrive".
        verified = ours in await self._subscribed_app_ids(waba_id, token)
        if not verified:
            log.error(
                "WABA %s: subscription was accepted but app %s does not read "
                "back as subscribed — inbound messages would be silently dropped",
                waba_id,
                ours,
            )
        return verified

    # ------------------------------------------------------- 4. read the state
    async def poll_status(self, waba_id: str, token: str) -> ProviderState:
        """What Meta currently believes about this tenant.

        Both reads are tolerated failing into a partial state rather than
        raising, because `ProviderState` is polled DURING onboarding when these
        legitimately are not all known yet, and `service._apply()` merges only
        truthy fields. A half-answer must not blank out what is already known.
        """
        waba = await self._request(
            "GET", waba_id, token=token, params={"fields": WABA_FIELDS}
        )
        numbers = await self._request(
            "GET",
            f"{waba_id}/phone_numbers",
            token=token,
            params={"fields": PHONE_FIELDS},
        )

        rows = numbers.get("data") or []
        first = rows[0] if rows else {}

        obo = waba.get("on_behalf_of_business_info") or {}

        return ProviderState(
            waba_id=waba.get("id") or waba_id,
            phone_number_id=first.get("id"),
            display_phone_number=first.get("display_phone_number"),
            verified_name=first.get("verified_name"),
            meta_business_id=obo.get("id"),
            quality_rating=first.get("quality_rating"),
            platform_type=first.get("platform_type"),
            messaging_limit=waba.get("whatsapp_business_manager_messaging_limit"),
            # A WABA Meta has stopped is not a WABA to promote to live.
            healthy=(waba.get("status") or "ACTIVE").upper() == "ACTIVE",
            raw={"waba": waba, "phone_numbers": rows},
        )
