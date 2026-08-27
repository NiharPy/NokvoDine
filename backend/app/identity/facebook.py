"""Facebook Login, used only to establish who somebody is.

THE SAME META APP AS EMBEDDED SIGNUP, deliberately, and there is no new setting
to configure. `settings.whatsapp_app_id` / `whatsapp_app_secret` are reused
because Meta user ids are APP-SCOPED: the id Facebook reports for a person is a
function of the app that asked, so signing in through a second app would hand
the same human a different id and, with it, a different console account. One
app, one identity namespace.

That reuse is also why this needs NO App Review. `public_profile` is granted to
every app by default, unlike the Advanced `whatsapp_business_management` that
Embedded Signup waits on (README §7) — so console sign-in works today, on the
same credentials the webhook HMAC already uses.

THE FLOW, and every step is load-bearing:

  1. The browser runs `FB.login` with `response_type: "code"`. What comes back
     is a short-lived, single-use code — NOT an access token. The token is
     minted here, server-side, and never touches the browser.
  2. `oauth/access_token` trades that code for a user token, using the app
     secret. A token that comes back from this call is OURS by construction.
  3. `debug_token` is still called, and this is not belt-and-braces. It is
     where the app id is checked and where the user id is READ FROM — the
     identity is derived from the grant Meta describes, never from anything
     the browser said.
  4. `GET /me` supplies a display name to seed the account with, and its id is
     cross-checked against step 3. If those two ever disagree, something is
     wrong in a way that should stop the sign-in rather than pick a winner.

WHY THIS DOES NOT SHARE `app/onboarding/meta.py`'s CLIENT. The request-building
is near enough identical and the ERROR SEMANTICS are not, which is the half
that matters. An onboarding failure is read by a NOKVO rep with the restaurant
owner beside them, so `app/api/admin.py` passes Meta's message through
verbatim. This runs on a public, unauthenticated login page where a Graph error
string is at best noise and at worst tells an attacker which leg refused. The
two therefore raise different exceptions and are mapped to different statuses,
and merging them would mean one call site deciding how loud the other should be.

NOTHING HERE TOUCHES THE DATABASE. It talks to Graph and returns a verified
identity; `app/api/auth.py` owns every write, the same split that keeps
`onboarding/meta.py` testable without a database.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

import httpx

from app.channels.meta import GRAPH_VERSION
from app.core.config import settings

log = logging.getLogger("nokvo.identity.facebook")

GRAPH_BASE = "https://graph.facebook.com"

# Identity only. `public_profile` yields an app-scoped id and a display name,
# needs no App Review, and carries no authority over anything the person owns.
#
# `email` is deliberately absent. It would need Advanced access, and NOKVO has
# nothing to do with it: accounts are keyed by the app-scoped id, and an email
# address here would only be a second, weaker key somebody would eventually be
# tempted to match accounts on. See `app/api/auth.py` for why matching on
# anything but the id is account takeover.
LOGIN_SCOPE = "public_profile"


class FacebookIdentityError(RuntimeError):
    """Meta refused, or could not be reached.

    `permanent` carries the same meaning it does in `app/onboarding/provider.py`
    — True when a retry sends the identical request to the identical refusal.
    """

    def __init__(self, message: str, *, permanent: bool) -> None:
        super().__init__(message)
        self.permanent = permanent


class FacebookNotConfigured(FacebookIdentityError):
    """No app id or secret. An operator problem, never the visitor's.

    Separate from the general error because the console must answer these two
    differently: a missing app secret is a 503 that says "unavailable", while a
    spent code is a 401 that says "try again". Telling a visitor to try again
    against a deployment that cannot possibly work is the worst of both.
    """

    def __init__(self) -> None:
        super().__init__(
            "Facebook sign-in needs WHATSAPP_APP_ID and WHATSAPP_APP_SECRET",
            permanent=True,
        )


@dataclass(frozen=True, slots=True)
class FacebookIdentity:
    """A person, as Meta describes them to THIS app.

    `user_id` is the app-scoped id. It is stable for this app forever and
    meaningless to any other, which is exactly the property an account key
    wants: it cannot be looked up, guessed from a profile URL, or carried over
    from somewhere else.

    `name` is a display name and is treated as untrusted decoration — it seeds
    a suggested console name on first sign-in and is never read again. Meta
    lets people change it; NOKVO accounts do not move when they do.
    """

    user_id: str
    name: str


class FacebookIdentityProvider:
    def __init__(self, *, timeout: float = 15.0, graph_version: str = GRAPH_VERSION):
        self._timeout = timeout
        self._version = graph_version

    @property
    def configured(self) -> bool:
        return bool(settings.whatsapp_app_id and settings.whatsapp_app_secret)

    def _url(self, path: str) -> str:
        return f"{GRAPH_BASE}/{self._version}/{path.lstrip('/')}"

    async def _request(
        self,
        path: str,
        *,
        token: str | None = None,
        params: dict | None = None,
    ) -> dict:
        """Every Graph call this module makes, and the only place errors are born.

        GET-only: establishing an identity reads, it never writes. Anything
        needing a POST would be doing something other than asking who somebody
        is, and should not be added here.
        """
        if not self.configured:
            raise FacebookNotConfigured()

        headers = {"Authorization": f"Bearer {token}"} if token else {}
        try:
            async with httpx.AsyncClient(timeout=self._timeout) as client:
                response = await client.get(
                    self._url(path), headers=headers, params=params
                )
        except httpx.HTTPError as exc:
            raise FacebookIdentityError(
                f"graph unreachable: {exc}", permanent=False
            ) from exc

        if response.status_code == 200:
            try:
                return response.json()
            except ValueError as exc:
                raise FacebookIdentityError(
                    f"graph returned non-JSON for {path}: {response.text[:200]}",
                    permanent=False,
                ) from exc

        error = {}
        try:
            error = (response.json() or {}).get("error") or {}
        except ValueError:
            pass

        if error.get("is_transient"):
            permanent = False
        else:
            permanent = 400 <= response.status_code < 500 and response.status_code != 429

        raise FacebookIdentityError(
            f"graph GET {path} failed HTTP {response.status_code}: "
            f"{error.get('message') or response.text[:200]}",
            permanent=permanent,
        )

    async def identify(self, code: str) -> FacebookIdentity:
        """Turn a login code into a verified identity, or raise."""
        if not code:
            raise FacebookIdentityError("no login code supplied", permanent=True)

        token = await self._exchange(code)
        user_id = await self._verified_user_id(token)
        return FacebookIdentity(user_id=user_id, name=await self._name(token, user_id))

    # ------------------------------------------------------- 1. code -> token
    async def _exchange(self, code: str) -> str:
        """Trade the login code for a user access token.

        `redirect_uri` IS SENT, AND IS EMPTY. That is not an oversight and it
        is the one line here that differs from
        `onboarding/meta.py:exchange_code`: a code minted by the JS SDK was
        never issued against a redirect, and Meta's contract for that case is
        an empty value rather than an absent parameter.

        The app secret travels as a query parameter because that is the
        documented shape of this endpoint. It is TLS-encrypted in transit and
        this function logs nothing, which together are the whole mitigation —
        so keep it that way, and never add a request log here.
        """
        data = await self._request(
            "oauth/access_token",
            params={
                "client_id": settings.whatsapp_app_id,
                "client_secret": settings.whatsapp_app_secret,
                "redirect_uri": "",
                "code": code,
            },
        )
        token = data.get("access_token") or ""
        if not token:
            raise FacebookIdentityError(
                f"code exchange returned no access_token (keys: {sorted(data)})",
                permanent=True,
            )
        return token

    # -------------------------------------------------- 2. whose token is it?
    async def _verified_user_id(self, token: str) -> str:
        """The app-scoped id, taken from Meta's own description of the token.

        THE APP ID CHECK IS THE POINT OF THIS CALL. `onboarding/meta.py`
        explains the confused-deputy shape it prevents there; here the stakes
        are higher, because the answer becomes a SESSION rather than a stored
        credential. A token minted for some other app, replayed at this
        endpoint, must never resolve to a NOKVO login — and the id inside such
        a token would be scoped to that other app anyway, so accepting it would
        also mean two different people can present the same id.

        The token was minted by `_exchange` a moment ago and so is already ours
        by construction. The check stays regardless: it costs one call, and it
        is what makes this function safe to reason about on its own rather than
        only in the order it happens to be called today.
        """
        data = await self._request(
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
            raise FacebookIdentityError(
                "Meta reports this login token is not valid", permanent=True
            )

        if str(info.get("app_id") or "") != str(settings.whatsapp_app_id):
            raise FacebookIdentityError(
                f"login token belongs to app {info.get('app_id')!r}, not ours",
                permanent=True,
            )

        user_id = str(info.get("user_id") or "")
        if not user_id:
            # A token with no user behind it — an app or system-user token.
            # Those authorise things; they are not somebody who can sign in.
            raise FacebookIdentityError(
                "this token names no Facebook user", permanent=True
            )
        return user_id

    # ---------------------------------------------------------- 3. their name
    async def _name(self, token: str, user_id: str) -> str:
        """A display name to seed the account with.

        The id is requested alongside it and compared, so that a `/me` answering
        for somebody other than the token we just verified stops the sign-in.
        There is no legitimate way for those to differ, which is precisely why
        a mismatch must not be smoothed over.
        """
        data = await self._request("me", token=token, params={"fields": "id,name"})
        if str(data.get("id") or "") != user_id:
            raise FacebookIdentityError(
                "Meta described this token as two different people", permanent=True
            )
        return str(data.get("name") or "").strip()
