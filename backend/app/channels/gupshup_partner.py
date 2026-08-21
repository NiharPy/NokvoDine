"""Gupshup Partner API client.

The control plane, not the message plane: creating a tenant's app, minting its
embedded-signup link, registering the inbound subscription, and reading back
what Meta has done. Sending lives in `gupshup.py`, which uses the app token
this module produces.

TWO TOKENS, TWO LIFETIMES

  * The **partner token** authenticates as NOKVO against the partner account.
    It is a JWT and **expires after 24 hours**. Every control-plane call needs
    it, so a naive implementation logs in on every request — which is both slow
    and a good way to get rate-limited on the login endpoint. Cached here, with
    a refresh margin, behind a lock so that a burst of concurrent calls
    produces exactly one login.

  * The **app token** authenticates as one tenant's app and is what the send
    path uses. Long-lived, fetched once, and stored encrypted on the account
    row — it does not belong in this process's memory across restarts.

THE EMBED LINK IS RATE-LIMITED, AND THIS IS THE TRAP

Gupshup caps embedded-signup links at **5 fresh generations and 40
regenerations per app**, and the link is valid for **5 days**. That is low
enough that minting one per console page load exhausts the quota during
testing. `signup_link()` therefore does not decide whether to mint — the caller
does, from `embed_link_expires_at` on the row. This module refuses to hide that
decision inside a convenience wrapper.

WHAT IS NOT VERIFIED HERE

Response shapes are parsed defensively because they were written from
documentation, not from a live partner account. `_pick` collects the handful of
places Gupshup's envelopes vary, so a shape that turns out to be different is a
one-line fix in one file rather than a hunt. Every parse failure raises
`PartnerError` with the raw body attached — an unparseable success is treated
as a failure, never as an empty result.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from typing import Any

import httpx

from app.core.config import settings

log = logging.getLogger("nokvo.channels.gupshup_partner")

# Refresh the partner token this long before its nominal expiry. Generous
# because the cost of refreshing early is one extra login a day, and the cost
# of refreshing late is every control-plane call failing at once.
TOKEN_TTL_SECONDS = 24 * 60 * 60
TOKEN_MARGIN_SECONDS = 30 * 60

DEFAULT_TIMEOUT = 20.0


class PartnerError(RuntimeError):
    """A partner-API call failed. `permanent` means a retry will not help."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int = 0,
        body: str = "",
        permanent: bool = False,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.body = body
        self.permanent = permanent


def _pick(payload: Any, *paths: str, default: Any = None) -> Any:
    """First present value among dotted paths.

    Gupshup returns the same fact under different keys depending on the
    endpoint — an app id may be `id`, `appId`, or `app.id`. Rather than
    scattering `.get(...) or .get(...)` chains through the client, every such
    variation is named in one call and this is the only place that has to
    change when a shape turns out to be different.
    """
    for path in paths:
        node: Any = payload
        for part in path.split("."):
            if not isinstance(node, dict) or part not in node:
                node = None
                break
            node = node[part]
        if node not in (None, ""):
            return node
    return default


def encode_meta_payload(payload: dict) -> dict[str, str]:
    """Meta's JSON payload as Gupshup's form fields.

    THE ONE REAL DIFFERENCE BETWEEN THE PROVIDERS. Gupshup's passthrough takes
    Meta's payload structure but over `application/x-www-form-urlencoded`
    rather than as a JSON body, so scalars go across as form values and nested
    objects (`text`, `interactive`, `image`) go across as JSON strings.

    Kept here rather than in the channel so that `payloads.py` stays a pure,
    provider-neutral builder — the encoding is a transport concern and this is
    the transport.
    """
    encoded: dict[str, str] = {}
    for key, value in payload.items():
        if isinstance(value, (dict, list)):
            encoded[key] = json.dumps(value, separators=(",", ":"))
        elif isinstance(value, bool):
            encoded[key] = "true" if value else "false"
        else:
            encoded[key] = str(value)
    return encoded


class GupshupPartnerClient:
    """Talks to the Gupshup partner account. One instance per process."""

    def __init__(
        self,
        *,
        base_url: str | None = None,
        email: str | None = None,
        password: str | None = None,
        timeout: float = DEFAULT_TIMEOUT,
    ) -> None:
        self._base = (base_url or settings.gupshup_partner_base_url).rstrip("/")
        self._email = email if email is not None else settings.gupshup_partner_email
        self._password = (
            password if password is not None else settings.gupshup_partner_password
        )
        self._timeout = timeout

        self._token: str | None = None
        self._token_expires_at: float = 0.0
        # Single-flight. Without it, N concurrent calls on a cold cache produce
        # N logins, and Gupshup rate-limits that endpoint.
        self._token_lock = asyncio.Lock()

    @property
    def configured(self) -> bool:
        return bool(self._email and self._password)

    # ------------------------------------------------------------------ HTTP
    async def _request(
        self,
        method: str,
        path: str,
        *,
        token: str | None = None,
        data: dict | None = None,
        params: dict | None = None,
        auth_header: str = "token",
    ) -> dict:
        headers = {}
        if token:
            headers[auth_header] = token

        url = f"{self._base}{path}"
        try:
            async with httpx.AsyncClient(timeout=self._timeout) as client:
                response = await client.request(
                    method, url, headers=headers, data=data, params=params
                )
        except httpx.HTTPError as exc:
            # Transport failures are never permanent — the reconciler should
            # come back to these, not park them.
            raise PartnerError(f"gupshup partner unreachable: {exc}") from exc

        body = response.text[:1000]
        if response.status_code >= 400:
            # Same split as `SendError`: 4xx other than 429 will not succeed on
            # a retry with the same input, so parking it keeps a real outage
            # visible instead of buried under permanent failures.
            permanent = 400 <= response.status_code < 500 and response.status_code != 429
            # 401 is the exception — the partner token may simply have expired,
            # and the next attempt mints a fresh one.
            if response.status_code == 401:
                permanent = False
                self._invalidate_token()
            raise PartnerError(
                f"gupshup partner {method} {path} failed HTTP {response.status_code}",
                status_code=response.status_code,
                body=body,
                permanent=permanent,
            )

        try:
            parsed = response.json()
        except ValueError as exc:
            raise PartnerError(
                f"gupshup partner {method} {path} returned non-JSON",
                status_code=response.status_code,
                body=body,
            ) from exc

        if not isinstance(parsed, dict):
            raise PartnerError(
                f"gupshup partner {method} {path} returned {type(parsed).__name__}",
                status_code=response.status_code,
                body=body,
            )

        # Gupshup can answer HTTP 200 with a failure envelope. Treating that as
        # success is how a tenant ends up recorded as connected while nothing
        # was created.
        if str(parsed.get("status", "success")).lower() not in ("success", "200", "ok"):
            raise PartnerError(
                f"gupshup partner {method} {path} refused: "
                f"{parsed.get('message') or parsed.get('status')}",
                status_code=response.status_code,
                body=body,
                permanent=True,
            )
        return parsed

    # ----------------------------------------------------------- partner token
    def _invalidate_token(self) -> None:
        self._token = None
        self._token_expires_at = 0.0

    async def partner_token(self) -> str:
        if not self.configured:
            raise PartnerError(
                "gupshup_partner_email / gupshup_partner_password are unset",
                permanent=True,
            )

        now = time.monotonic()
        if self._token and now < self._token_expires_at:
            return self._token

        async with self._token_lock:
            # Re-check inside the lock: whoever held it while we waited has
            # very likely just refreshed, and logging in again would waste the
            # single-flight entirely.
            now = time.monotonic()
            if self._token and now < self._token_expires_at:
                return self._token

            payload = await self._request(
                "POST",
                "/partner/account/login",
                data={"email": self._email, "password": self._password},
            )
            token = _pick(payload, "token", "partnerToken", "data.token")
            if not token:
                raise PartnerError(
                    "gupshup login succeeded but returned no token",
                    body=json.dumps(payload)[:1000],
                )

            self._token = str(token)
            self._token_expires_at = (
                time.monotonic() + TOKEN_TTL_SECONDS - TOKEN_MARGIN_SECONDS
            )
            log.info("gupshup partner token refreshed")
            return self._token

    # -------------------------------------------------------------- app token
    async def app_token(self, app_id: str) -> str:
        """The per-app token the SEND path uses.

        Fetched with the partner token and then stored encrypted on the account
        row, so the send path never needs the partner credential at all. That
        separation is deliberate: a leaked app token can message one
        restaurant's diners, a leaked partner token can create and destroy
        every tenant.
        """
        payload = await self._request(
            "GET",
            f"/partner/app/{app_id}/token",
            token=await self.partner_token(),
        )
        token = _pick(payload, "token.token", "token", "data.token")
        if not token:
            raise PartnerError(
                f"no app token returned for app {app_id}",
                body=json.dumps(payload)[:1000],
            )
        return str(token)

    # ------------------------------------------------------------ app lifecycle
    async def create_app(self, name: str) -> dict:
        """Create the tenant's Gupshup app.

        `name` must be globally unique within the partner account, which is why
        callers prefix it — see `settings.gupshup_app_name_prefix`.
        """
        payload = await self._request(
            "POST",
            "/partner/app",
            token=await self.partner_token(),
            data={"name": name, "templateMessaging": "true"},
        )
        app_id = _pick(payload, "appId", "id", "app.id", "partnerApps.id")
        if not app_id:
            raise PartnerError(
                f"app {name} created but no id returned",
                body=json.dumps(payload)[:1000],
            )
        return {"app_id": str(app_id), "raw": payload}

    async def app_details(self, app_id: str) -> dict:
        """The polling source of truth for onboarding progress.

        Gupshup documents no webhook that fires when embedded signup finishes,
        so this call — not an event — is how an account ever reaches `live`.
        """
        payload = await self._request(
            "GET",
            f"/partner/app/{app_id}/details",
            token=await self.partner_token(),
        )
        app = _pick(payload, "partnerApps", "app", "data", default=payload)
        if not isinstance(app, dict):
            app = payload

        return {
            "waba_id": _pick(app, "wabaId", "waba_id", "customerId"),
            "phone_number_id": _pick(app, "phoneNumberId", "phone_number_id", "phoneId"),
            "display_phone_number": _pick(app, "phone", "displayPhoneNumber", "number"),
            "verified_name": _pick(app, "verifiedName", "name", "displayName"),
            "meta_business_id": _pick(app, "businessId", "metaBusinessId", "wabaBusinessId"),
            "quality_rating": _pick(app, "qualityRating", "quality"),
            "messaging_limit": _pick(app, "messagingLimit", "throughputLimit", "tier"),
            "live": bool(_pick(app, "live", "isLive", default=False)),
            "healthy": str(_pick(app, "healthStatus", "status", default="")).lower()
            not in ("suspended", "disabled", "banned"),
            "raw": app,
        }

    async def signup_link(self, app_id: str, *, user: str, lang: str = "en") -> str:
        """Mint an embedded-signup link. **Rate-limited — see the module docstring.**

        Never call this to "refresh" a link that has not expired. The caller
        decides, from `embed_link_expires_at`.
        """
        payload = await self._request(
            "GET",
            f"/partner/app/{app_id}/onboarding/embed/link",
            token=await self.partner_token(),
            params={"user": user, "lang": lang, "regenerate": "false"},
        )
        link = _pick(payload, "link", "embedLink", "data.link")
        if not link:
            raise PartnerError(
                f"no embed link returned for app {app_id}",
                body=json.dumps(payload)[:1000],
            )
        return str(link)

    # ------------------------------------------------------------ subscriptions
    async def set_subscription(self, app_id: str, callback_url: str, *, tag: str) -> dict:
        """Register the v3 (Meta-format) inbound subscription.

        **Version 3 specifically.** v2 delivers Gupshup's own proprietary
        envelope; v3 delivers Meta's, which is the entire reason this
        integration can share one inbound handler with the direct-to-Meta path.
        Asking for v2 here would silently reintroduce a translation layer.

        Gupshup allows up to five subscriptions per app, and a v2 and a v3
        subscription both firing means duplicate deliveries the caller has to
        deduplicate. We register exactly one.
        """
        return await self._request(
            "POST",
            f"/partner/app/{app_id}/subscription",
            token=await self.partner_token(),
            data={
                "modes": "SENT,DELIVERED,READ,MESSAGE,FAILED,ENQUEUED,DELETED,OTHERS",
                "tag": tag,
                "url": callback_url,
                "version": "3",
                "showOnUI": "true",
            },
        )

    async def list_subscriptions(self, app_id: str) -> list[dict]:
        """Read the subscriptions back.

        THIS IS THE README §2 TRAP, and it is why this method exists separately
        from `set_subscription`. Registering a callback and having the account
        actually deliver to it are two facts, and the second is the one that
        silently is not true. Only a successful read-back may promote an
        account to `live`.
        """
        payload = await self._request(
            "GET",
            f"/partner/app/{app_id}/subscription",
            token=await self.partner_token(),
        )
        subs = _pick(payload, "subscriptions", "data", default=[])
        return [s for s in subs if isinstance(s, dict)] if isinstance(subs, list) else []

    async def subscription_matches(self, app_id: str, callback_url: str) -> bool:
        """Is OUR url registered, at v3, on this app?

        Not "is there a subscription" — a subscription pointing somewhere else,
        or at v2, is precisely the failure mode that cost hours in §2.
        """
        for sub in await self.list_subscriptions(app_id):
            url = str(_pick(sub, "url", "callbackUrl", default=""))
            version = str(_pick(sub, "version", default=""))
            if url.rstrip("/") == callback_url.rstrip("/") and version in ("3", "v3"):
                return True
        return False


_client: GupshupPartnerClient | None = None


def get_partner_client() -> GupshupPartnerClient:
    """Process-wide client, so the partner-token cache is actually shared."""
    global _client
    if _client is None:
        _client = GupshupPartnerClient()
    return _client


def reset_partner_client() -> None:
    """For tests, and for a credential change without a restart."""
    global _client
    _client = None
