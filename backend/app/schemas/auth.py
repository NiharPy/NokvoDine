"""Request and response models for auth.

Validation lives here rather than in the route so the rules are visible in the
generated OpenAPI schema and the frontend can mirror them.
"""

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field

NAME_PATTERN = r"^[A-Za-z0-9._-]+$"


# `SignupRequest` was deleted with `POST /api/auth/signup` on 2026-08-27.
# Nothing self-serve creates a console account any more: owners get one from
# Embedded Signup, staff from `python -m app.promote --create`. `NAME_PATTERN`
# above outlives it — `app/identity/owner.py` derives names against the same
# alphabet, and `promote.py` validates against it.


# `LoginRequest` and `PasswordRequest` were deleted with `POST /api/auth/login`
# and `PUT /api/auth/password` on 2026-09-03 (README §76). There is no password
# anywhere in this system any more: staff sign in with Google and a TOTP code,
# owners with a WhatsApp one-time code.


class MfaEnrolOut(BaseModel):
    """A fresh secret, shown exactly once.

    ⚠️ EVERY FIELD HERE IS A SECRET AND NONE OF IT IS RECOVERABLE. The secret is
    encrypted at rest and the recovery codes are hashed, so this response is the
    only moment either exists in a readable form. It is never logged and never
    returned a second time.
    """

    #: The `otpauth://` URI, for the QR the browser draws.
    uri: str
    #: The same secret as text, for typing in by hand when a camera will not
    #: cooperate. Authenticator apps all accept it.
    secret: str
    recovery_codes: list[str]


class MfaConfirmRequest(BaseModel):
    code: str = Field(min_length=6, max_length=32)


class MfaStatusOut(BaseModel):
    """What the console needs to decide whether to nag."""

    required: bool
    enrolled: bool
    #: When the Google-alone window closes, if one is open.
    grace_ends_at: datetime | None = None
    recovery_codes_left: int = 0


class FacebookCodeRequest(BaseModel):
    """What Meta's popup hands the browser, and the whole of what we accept.

    ONE FIELD, AND IT IS NOT AN ACCESS TOKEN. The `code` is short-lived,
    single-use, and worthless without the app secret, so the token is minted
    server-side where the browser never sees it.

    There is deliberately no `user_id` or `name` alongside it. Meta's SDK will
    happily tell the page who signed in, and accepting that would mean the
    claim "I am this person" arriving from the same machine as the request —
    which is not a claim, it is a wish. Everything about the identity is
    derived from the code: `app/identity/facebook.py`.
    """

    code: str = Field(min_length=1, max_length=1024)


class WhatsAppCodeRequest(BaseModel):
    """A phone number asking for a sign-in code.

    Loose on purpose — people type their own number with spaces, a `+`, or
    brackets, and `normalize_phone` strips all of it. Refusing the format would
    be correct and would help nobody.
    """

    phone: str = Field(min_length=6, max_length=32)


class WhatsAppVerifyRequest(BaseModel):
    phone: str = Field(min_length=6, max_length=32)
    code: str = Field(min_length=4, max_length=10)


class WhatsAppLoginConfig(BaseModel):
    """Whether WhatsApp sign-in can work on this deployment.

    Public and unauthenticated, like `FacebookConfig` — the page that needs it
    is the one nobody has signed into yet.
    """

    ready: bool


class FacebookConfig(BaseModel):
    """What the login page needs to open Meta's popup.

    PUBLIC AND UNAUTHENTICATED, unlike `/api/admin/signup-config`, because the
    page that needs it is the one nobody has signed into yet. Nothing here is a
    secret: an app id is public by design, and the app secret it pairs with
    never leaves the server.
    """

    app_id: str
    graph_version: str
    scope: str
    # False when the app id or secret is unset. The console hides the button
    # rather than offering one that opens a popup Meta will refuse.
    ready: bool


class GoogleCodeRequest(BaseModel):
    """What Google's popup hands the browser. Same shape and same reasoning as
    `FacebookCodeRequest`: one field, and it is not a token. Nothing about who
    the code belongs to is accepted from the caller — that is derived entirely
    from the code itself, server-side, in `app/identity/google.py`.
    """

    code: str = Field(min_length=1, max_length=2048)


class GoogleConfig(BaseModel):
    """What the login page needs to open Google's popup.

    PUBLIC AND UNAUTHENTICATED, same reasoning as `FacebookConfig`. The client
    id is public by design; the client secret it pairs with never leaves the
    server.
    """

    client_id: str
    scope: str
    ready: bool


class GoogleMfaRequest(BaseModel):
    """The second step of staff sign-in, once identity is already proven.

    `pending` is the token `POST /api/auth/google` returned with its 428 — see
    `app/core/security.py:create_mfa_pending_token`. It is not a session and
    buys nothing on its own; it is what lets this request skip re-proving
    identity with Google a second time in the same minute.
    """

    pending: str = Field(min_length=1, max_length=2048)
    code: str = Field(min_length=1, max_length=32)


class UserOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    restaurant_id: int | None
    # Whether each proof of identity exists — never the proofs themselves. The
    # Facebook id and the Google subject both stay server side; there is no
    # reason to publish an account key.
    facebook_linked: bool
    google_bound: bool
    # Returned so the console knows which surfaces to render. It is not what
    # authorises anything — every request is checked server-side regardless —
    # and a user only ever sees their OWN role, via /api/auth/me.
    role: str
    created_at: datetime

    #: What this restaurant's plan unlocks, so the console can render the right
    #: tabs on FIRST PAINT.
    #:
    #: ⚠️ ON THE SESSION RATHER THAN A SECOND REQUEST, and that is the whole
    #: reason: a nav that fetches its own entitlements shows every tab for a
    #: beat and then removes some, which reads as the page breaking. `/me` is
    #: already fetched before anything renders.
    #:
    #: ⚠️ AND IT DECIDES WHAT IS DRAWN, NEVER WHAT IS ALLOWED — the same
    #: sentence `role` above carries. `campaigns.require_plan` and
    #: `analytics.require_analytics` refuse the requests; this only tidies a
    #: toolbar.
    #:
    #: Empty for staff accounts, which have no restaurant and no plan.
    features: dict[str, bool] = Field(default_factory=dict)
