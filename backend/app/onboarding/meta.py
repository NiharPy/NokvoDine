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
    ) -> dict:
        """One place where Graph errors become `OnboardingError`.

        The transient/permanent split matches `app/channels/meta.py`: a
        transport failure is never permanent because nothing refused the
        request, while a 4xx that is not 429 will fail identically on retry.
        Graph also self-declares with `error.is_transient`, and that is trusted
        over the status code when present — it is the only signal that
        distinguishes an overloaded Graph from a genuinely bad request.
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
                    method, self._url(path), headers=headers, params=params, json=json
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
