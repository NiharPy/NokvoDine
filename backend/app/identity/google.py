"""Google Sign-In, used only to establish who a NOKVO staff member is.

README §74. Owners never reach this — they sign in with a WhatsApp code
(`app/identity/whatsapp.py`); this module exists for `superadmin` and
`ultraadmin` only, and `app/api/auth.py` is the one place that enforces that.

A STANDALONE OAUTH CLIENT, unlike Facebook. `identity/facebook.py` reuses
`whatsapp_app_id`/`whatsapp_app_secret` because Meta ids are app-scoped and a
second Meta app would hand the same human a different id; Google carries no
such coupling, so this gets its own client id and secret
(`settings.google_client_id` / `google_client_secret`) and needs no App
Review. `http://localhost:3000` IS a valid authorized JavaScript origin for a
Google client, unlike the Meta app §39 found untestable outside production.

THE FLOW, and every step is load-bearing, same shape as `facebook.py`'s:

  1. The browser runs Google Identity Services' popup code flow. What comes
     back is a short-lived, single-use authorization code — never a token.
  2. `POST https://oauth2.googleapis.com/token` trades that code for an
     `id_token`, using the client secret. ⚠️ `redirect_uri` MUST be the literal
     string `"postmessage"` — Google's fixed value for a code that came from a
     popup rather than a redirect, the exact analogue of Facebook's empty
     `redirect_uri` for the same reason: the code was never issued against a
     redirect at all.
  3. The `id_token` — a JWT Google itself signed — is verified LOCALLY against
     Google's own JWKS, checking signature, `aud == google_client_id`, `iss`,
     and expiry. This is the analogue of `debug_token`'s app-id check: a token
     minted for a different client, replayed here, must never resolve to a
     NOKVO session, and verifying it locally is what makes that true without
     an extra round trip to Google for every sign-in.
  4. `email_verified` must be true. The whole provisioning model
     (`app/promote.py --google-email`) matches a staff row by email once, and
     an unverified email is a claim rather than a fact.

⚠️ THE JWKS IS FETCHED WITH `httpx`, NOT `jwt.PyJWKClient`. `PyJWKClient` does
its own blocking `urllib` call, which would stall the event loop this whole
app runs on — and every test in this codebase that fakes an outbound call does
it by monkeypatching `httpx.AsyncClient` (`tests/api/conftest.py:graph`), so a
JWKS fetched any other way is a JWKS this suite cannot mock.

NOTHING HERE TOUCHES THE DATABASE. It talks to Google and returns a verified
identity; `app/api/auth.py` owns every write, the same split
`identity/facebook.py` draws.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from typing import Any

import httpx
import jwt

from app.core.config import settings

log = logging.getLogger("nokvo.identity.google")

TOKEN_URL = "https://oauth2.googleapis.com/token"
JWKS_URL = "https://www.googleapis.com/oauth2/v3/certs"

#: Google issues from either form across its own documentation; both are seen
#: in the wild on real tokens.
ISSUERS = ("accounts.google.com", "https://accounts.google.com")

#: Google's fixed sentinel for a code issued to a popup rather than a
#: redirect. See the module docstring, step 2.
POPUP_REDIRECT_URI = "postmessage"

#: How long a cached JWKS key is trusted before a stale cache is assumed and
#: refetched unconditionally, even if every `kid` still resolves. Google
#: rotates keys infrequently; this is a ceiling, not the normal path — the
#: normal path is an unrecognised `kid` triggering an immediate refetch below.
_JWKS_MAX_AGE_SECONDS = 3600.0


class GoogleIdentityError(RuntimeError):
    """Google refused, or could not be reached.

    `permanent` carries the same meaning `identity/facebook.py` gives it: True
    when a retry sends the identical request to the identical refusal.
    """

    def __init__(self, message: str, *, permanent: bool) -> None:
        super().__init__(message)
        self.permanent = permanent


class GoogleNotConfigured(GoogleIdentityError):
    """No client id or secret. An operator problem, never the visitor's.

    Separate from the general error for the same reason
    `FacebookNotConfigured` is: a missing client secret is a 503 that says
    "unavailable", a spent code is a 401 that says "try again", and telling a
    visitor to try again against a deployment that cannot possibly work is
    the worst of both.
    """

    def __init__(self) -> None:
        super().__init__(
            "Google sign-in needs GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET",
            permanent=True,
        )


def is_org_address(email: str) -> bool:
    """Whether this address sits on a domain `settings.staff_email_domains`
    names.

    README §76. ONE HALF OF THE ALLOWLIST RULE, and it lives here rather than
    in `app/api/auth.py` or `app/api/ultra.py` because both call it and this
    module already owns "what Google told us about this person". It touches
    no database, per the module docstring's own split.

    ⚠️ THE LOCAL PART IS IGNORED ENTIRELY. This says nothing about WHO at the
    domain — only an ultraadmin-provisioned row decides that. Checking the
    domain here and the row elsewhere is what stops either check alone from
    being sufficient.
    """
    domains = {d.strip().lower() for d in settings.staff_email_domains if d.strip()}
    if not domains:
        return False
    _, _, domain = email.strip().lower().rpartition("@")
    return bool(domain) and domain in domains


@dataclass(frozen=True, slots=True)
class GoogleIdentity:
    """A person, as Google's own signature describes them.

    `subject` is the `sub` claim — stable for this client forever, and the
    only field `app/api/auth.py` matches a returning sign-in on. `email` is
    what PROVISIONS a staff row the first time, once — never the login key
    after that, so a Workspace address reassigned to somebody new cannot
    inherit the previous holder's session. `name` is untrusted decoration,
    exactly as `FacebookIdentity.name` is.
    """

    subject: str
    email: str
    name: str


class _JWKSCache:
    """Google's signing keys, by `kid`.

    MODULE-LEVEL AND SHARED, not per-request. A `GoogleIdentityProvider` is
    constructed fresh for every sign-in attempt (`facebook.py`'s pattern), and
    a cache scoped to that instance would refetch Google's JWKS on every
    single login — the opposite of what a cache is for.
    """

    def __init__(self) -> None:
        self._keys: dict[str, Any] = {}
        self._fetched_at: float = 0.0

    def get(self, kid: str) -> Any | None:
        if time.monotonic() - self._fetched_at > _JWKS_MAX_AGE_SECONDS:
            return None
        return self._keys.get(kid)

    def replace(self, keys: dict[str, Any]) -> None:
        self._keys = keys
        self._fetched_at = time.monotonic()


_jwks_cache = _JWKSCache()


class GoogleIdentityProvider:
    def __init__(self, *, timeout: float = 15.0):
        self._timeout = timeout

    @property
    def configured(self) -> bool:
        return bool(settings.google_client_id and settings.google_client_secret)

    async def identify(self, code: str) -> GoogleIdentity:
        """Turn a login code into a verified identity, or raise."""
        if not code:
            raise GoogleIdentityError("no login code supplied", permanent=True)
        if not self.configured:
            raise GoogleNotConfigured()

        id_token = await self._exchange(code)
        return await self._verify(id_token)

    # ------------------------------------------------------- 1. code -> token
    async def _exchange(self, code: str) -> str:
        """Trade the login code for an `id_token`. See step 2 above."""
        try:
            async with httpx.AsyncClient(timeout=self._timeout) as client:
                response = await client.post(
                    TOKEN_URL,
                    data={
                        "client_id": settings.google_client_id,
                        "client_secret": settings.google_client_secret,
                        "code": code,
                        "grant_type": "authorization_code",
                        # ⚠️ NOT the app's actual URL. See the module docstring.
                        "redirect_uri": POPUP_REDIRECT_URI,
                    },
                )
        except httpx.HTTPError as exc:
            raise GoogleIdentityError(
                f"token endpoint unreachable: {exc}", permanent=False
            ) from exc

        if response.status_code != 200:
            raise GoogleIdentityError(
                f"token exchange failed HTTP {response.status_code}: "
                f"{response.text[:200]}",
                permanent=400 <= response.status_code < 500
                and response.status_code != 429,
            )

        try:
            data = response.json()
        except ValueError as exc:
            raise GoogleIdentityError(
                "token endpoint returned non-JSON", permanent=False
            ) from exc

        id_token = data.get("id_token") or ""
        if not id_token:
            raise GoogleIdentityError(
                f"token exchange returned no id_token (keys: {sorted(data)})",
                permanent=True,
            )
        return id_token

    # --------------------------------------------------- 2. verify the token
    async def _verify(self, id_token: str) -> GoogleIdentity:
        try:
            header = jwt.get_unverified_header(id_token)
        except jwt.InvalidTokenError as exc:
            raise GoogleIdentityError(
                f"id_token is malformed: {exc}", permanent=True
            ) from exc

        kid = header.get("kid")
        if not kid:
            raise GoogleIdentityError("id_token carries no key id", permanent=True)

        key = await self._key_for(kid)

        try:
            payload = jwt.decode(
                id_token,
                key,
                algorithms=["RS256"],
                audience=settings.google_client_id,
                issuer=ISSUERS,
            )
        except jwt.InvalidTokenError as exc:
            raise GoogleIdentityError(
                f"id_token failed verification: {exc}", permanent=True
            ) from exc

        # ⚠️ A CLAIM, NOT YET A FACT, UNTIL THIS. See the module docstring.
        if not payload.get("email_verified"):
            raise GoogleIdentityError(
                "Google reports this email is not verified", permanent=True
            )

        subject = str(payload.get("sub") or "")
        email = str(payload.get("email") or "").strip().lower()
        if not subject or not email:
            raise GoogleIdentityError(
                "id_token is missing sub or email", permanent=True
            )

        return GoogleIdentity(
            subject=subject,
            email=email,
            name=str(payload.get("name") or "").strip(),
        )

    async def _key_for(self, kid: str) -> Any:
        """The RSA public key for `kid`, fetching or refetching as needed.

        ⚠️ AN UNRECOGNISED `kid` REFRESHES ONCE, UNCONDITIONALLY. Google
        rotates its signing keys, and a key absent from a cache that is merely
        old is expected, not an error — the fix is one more fetch, not a
        refusal. A `kid` still missing after that really does belong to
        nobody this deployment trusts.
        """
        key = _jwks_cache.get(kid)
        if key is not None:
            return key

        await self._refresh_jwks()
        key = _jwks_cache.get(kid)
        if key is None:
            raise GoogleIdentityError(
                f"no JWKS key matches kid {kid!r}", permanent=True
            )
        return key

    async def _refresh_jwks(self) -> None:
        try:
            async with httpx.AsyncClient(timeout=self._timeout) as client:
                response = await client.get(JWKS_URL)
        except httpx.HTTPError as exc:
            raise GoogleIdentityError(
                f"JWKS unreachable: {exc}", permanent=False
            ) from exc

        if response.status_code != 200:
            raise GoogleIdentityError(
                f"JWKS fetch failed HTTP {response.status_code}", permanent=False
            )

        try:
            raw_keys = (response.json() or {}).get("keys") or []
        except ValueError as exc:
            raise GoogleIdentityError(
                "JWKS endpoint returned non-JSON", permanent=False
            ) from exc

        keys: dict[str, Any] = {}
        for jwk in raw_keys:
            kid = jwk.get("kid")
            if not kid:
                continue
            try:
                keys[kid] = jwt.algorithms.RSAAlgorithm.from_jwk(jwk)
            except (jwt.InvalidKeyError, ValueError, TypeError) as exc:
                # One malformed key must not cost every other one in the set.
                log.warning("google jwks: could not parse key %s: %s", kid, exc)
                continue

        _jwks_cache.replace(keys)
