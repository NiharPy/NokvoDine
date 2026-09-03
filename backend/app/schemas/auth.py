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


class LoginRequest(BaseModel):
    name: str = Field(min_length=1, max_length=32)
    password: str = Field(min_length=1, max_length=128)

    #: The six-digit authenticator code, or a recovery code.
    #:
    #: ⚠️ OPTIONAL IN THE SCHEMA, REQUIRED BY THE ROUTE, AND THAT SPLIT IS
    #: DELIBERATE. The browser cannot know whether an account needs one until
    #: the password has been checked — asking every visitor for a code would
    #: answer "is this account staff with MFA?" to anyone who typed a name. So
    #: the first request omits it, the route answers 428, and the form asks.
    code: str | None = Field(default=None, max_length=32)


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
    #: When the password-only window closes, if one is open.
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


class PasswordRequest(BaseModel):
    """Set or change the password on the account already signed in.

    `current_password` is OPTIONAL IN THE SCHEMA AND REQUIRED BY THE ROUTE
    whenever the account has one. The rule cannot live here, because it depends
    on the caller's own row rather than on the request: an account created
    through Facebook has no current password to supply, and demanding one would
    make the "set a password first" that `unlink_facebook` asks for impossible
    to satisfy.
    """

    current_password: str | None = Field(default=None, max_length=128)
    new_password: str = Field(min_length=8, max_length=128)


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
    #: README §74. Whether password sign-in is refused for staff. The account
    #: screen reads this to decide whether the password card still means
    #: anything to show — not a secret, and cheaper to serve here than to add
    #: a second config endpoint for one boolean.
    staff_google_only: bool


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
    # account screen needs both: to offer linking, and to refuse an unlink that
    # would leave nobody able to sign in. The Facebook id itself stays server
    # side; there is no reason to publish an account key.
    facebook_linked: bool
    google_bound: bool
    has_password: bool
    # Returned so the console knows which surfaces to render. It is not what
    # authorises anything — every request is checked server-side regardless —
    # and a user only ever sees their OWN role, via /api/auth/me.
    role: str
    created_at: datetime
