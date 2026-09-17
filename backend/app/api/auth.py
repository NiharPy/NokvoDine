"""Login, logout, Facebook sign-in, and the current-user probe.

README §76. TWO PROOFS, ONE CLAIM, AND THEY ARE NOT OFFERED TO THE SAME
PEOPLE.

    restaurant owners  ->  WhatsApp one-time code (Facebook exists, unused)
    NOKVO staff        ->  Google, then a TOTP code

Neither proof is a password. There is no password anywhere in this system —
not on `users`, not in any request this file accepts, not in `python -m
app.promote`. A restaurant's account is created by the Embedded Signup that
connects them (`app/identity/owner.py`), from the Facebook identity the owner
proved at the table; what a merchant can prove about themselves is exactly
what they proved to Meta. A staff account is created by an ultraadmin, who
enters an email on the organisation's domain (`app/identity/google.py`); what
a staff member can prove about themselves is exactly what they proved to
Google, then to an authenticator app.

THERE IS NO SIGNUP ROUTE. Owners get an account from onboarding; staff get one
from an ultraadmin in `/ultra` or from `python -m app.promote <name> --create`,
which needs database access. An open endpoint that mints console accounts
serves neither and was, until 2026-08-27, the way anyone on the internet could
create a row in `users`.

Neither proof establishes anything beyond identity. `role` and `restaurant_id`
decide what a session can do, and no route in this file writes either.
"""

import logging
from typing import Annotated

from fastapi import APIRouter, Cookie, Depends, HTTPException, Response, status
from fastapi.responses import JSONResponse
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.channels.meta import GRAPH_VERSION
from app.core.config import settings
from app.core import mfa
from app.core.db import get_session
from app.core.ratelimit import SlidingWindow, allow as rate_allow
from app.core.security import (
    create_mfa_pending_token,
    create_session_token,
    read_mfa_pending_token,
    read_session_token,
)
from app.identity.facebook import (
    LOGIN_SCOPE,
    FacebookIdentity,
    FacebookIdentityError,
    FacebookIdentityProvider,
    FacebookNotConfigured,
)
from app.identity.google import (
    GoogleIdentity,
    GoogleIdentityError,
    GoogleIdentityProvider,
    GoogleNotConfigured,
    is_org_address,
)
from app.identity.sender import deliver
from app.models import RecoveryCode, User
from app.models.whatsapp import ACTIVE, ChannelProvider, WhatsAppAccount
from app.identity.whatsapp import (
    CODE_TTL,
    WhatsAppLogin,
    WhatsAppLoginError,
)
from app.schemas.auth import (
    MfaStatusOut,
    MfaEnrolOut,
    MfaConfirmRequest,
    FacebookCodeRequest,
    FacebookConfig,
    GoogleCodeRequest,
    GoogleConfig,
    GoogleMfaRequest,
    UserOut,
    WhatsAppCodeRequest,
    WhatsAppLoginConfig,
    WhatsAppVerifyRequest,
)

log = logging.getLogger("nokvo.api.auth")

router = APIRouter(prefix="/api/auth", tags=["auth"])

SessionDep = Annotated[AsyncSession, Depends(get_session)]


def _set_session_cookie(response: Response, user_id: int) -> None:
    response.set_cookie(
        key=settings.session_cookie_name,
        value=create_session_token(user_id),
        max_age=settings.session_ttl_minutes * 60,
        httponly=True,
        secure=settings.cookie_secure,
        samesite="lax",
        path="/",
    )


async def current_user(
    db: SessionDep,
    nokvo_session: Annotated[str | None, Cookie()] = None,
) -> User:
    user_id = read_session_token(nokvo_session) if nokvo_session else None
    if user_id is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Not signed in")

    user = await db.get(User, user_id)
    if user is None:
        # Token is valid but the account is gone.
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Not signed in")
    return user


CurrentUser = Annotated[User, Depends(current_user)]


# THERE IS NO SIGNUP ROUTE, SINCE 2026-08-27, AND NO LOGIN ROUTE EITHER, SINCE
# 2026-09-03 (README §76).
#
# Signup created a name-and-password account for anyone who asked, and its
# comment recorded the vulnerability that had already been closed inside it:
# attaching a stranger to the only restaurant. Login outlived it briefly as
# the staff-only door, until the second door closed too — every account this
# file can sign in now proves itself to a third party (Meta, Google) that
# NOKVO does not control the credentials of, and there is no password left in
# `users` for a route like this one to check.
#
# Owners:  created by `POST /api/admin/restaurants/onboard`, from the Facebook
#          identity proved during Embedded Signup. See `app/identity/owner.py`.
# Staff:   an ultraadmin in `/ultra`, or `python -m app.promote <name>
#          --create --superadmin --google-email <addr>@<org domain>`, which
#          requires database access — the same trust boundary that mints the
#          first one.
#
# The deleted signup route's real lesson is kept because it is still true of every
# route here: signup used to call `_sole_restaurant_id()`, attaching each new
# account to the only restaurant whenever exactly one existed. On a
# one-restaurant deployment — which is every deployment before the first sales
# week — any stranger who knew the hostname received a working session for a
# real restaurant: its orders, and with them every diner's phone number; its
# menu and prices; its WhatsApp connection. Demonstrated against this
# application on 2026-08-23, not theorised. Attaching an account is an explicit
# act by somebody who already has authority, and nothing in this file does it.


#: The per-ACCOUNT budget for authenticator codes. Ten a minute is generous for
#: a human retyping a code and nowhere near enough to walk a million of them —
#: at this rate the space takes about two centuries.
_MFA_ATTEMPTS = SlidingWindow(limit=10, window=60.0)


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
async def logout(response: Response) -> None:
    response.delete_cookie(
        key=settings.session_cookie_name,
        httponly=True,
        secure=settings.cookie_secure,
        samesite="lax",
        path="/",
    )


@router.get("/me", response_model=UserOut)
async def me(user: CurrentUser, db: SessionDep) -> UserOut:
    """Who is signed in, and what their plan draws.

    ⚠️ **THE FEATURES ARE COMPUTED HERE, NOT DERIVED IN THE BROWSER.**
    `lib/api.ts` keeps a copy of the plan table for the pricing cards and it has
    already drifted — its `Plan` type has no `marketing` field at all — so a
    console deriving entitlement from it would be reading a table that cannot
    answer. See `app/billing/entitlements.py`.
    """
    from app.billing.entitlements import features_for

    features = await features_for(db, user.restaurant_id)
    return UserOut(
        id=user.id,
        name=user.name,
        restaurant_id=user.restaurant_id,
        facebook_linked=user.facebook_linked,
        google_bound=user.google_bound,
        role=user.role.value if hasattr(user.role, "value") else str(user.role),
        created_at=user.created_at,
        features={
            "marketing": features.marketing,
            "analytics": features.analytics,
            "priority": features.priority,
        },
    )


# --------------------------------------------------------------- second factor
#
# ⚠️ THIS SURFACE EXISTS BECAUSE THE GRACE WINDOW DEMANDS IT. Enforcement began
# as "enrol out of band with `python -m app.mfa`, then deploy", which made
# correct operation depend on process being perfect exactly once — one person
# who had not enrolled, or whose phone broke the day before, was locked out with
# no repair short of editing `users` in production.
#
# The grace window fixes that, and immediately creates its own obligation: a
# banner telling somebody to enrol is worthless if enrolment only exists as a
# terminal command on a machine holding database credentials. So enrolment is
# something a signed-in person can complete in the browser they are already in.
#
# ⚠️ AND ONLY FOR THEMSELVES. There is no user parameter anywhere below. A route
# that enrolled somebody else would be a route that replaces their second factor
# — which is precisely how you take an account over rather than protect one.
# `python -m app.mfa` remains the break-glass path, for the account that cannot
# sign in at all to reach this.


@router.get("/mfa", response_model=MfaStatusOut)
async def mfa_status(user: CurrentUser, db: SessionDep) -> MfaStatusOut:
    """Whether this account still owes an enrolment, and how long it has."""
    enrolled = await mfa.is_enrolled(db, user)
    left = 0
    if enrolled:
        left = len(
            (
                await db.execute(
                    select(RecoveryCode).where(
                        RecoveryCode.user_id == user.id,
                        RecoveryCode.used_at.is_(None),
                    )
                )
            )
            .scalars()
            .all()
        )
    return MfaStatusOut(
        required=mfa.requires_mfa(user),
        enrolled=enrolled,
        # Reported even when enrolled, so the console can say the window closed
        # rather than silently dropping the subject.
        grace_ends_at=user.mfa_grace_ends_at,
        recovery_codes_left=left,
    )


@router.post("/mfa/enrol", response_model=MfaEnrolOut)
async def mfa_enrol(user: CurrentUser, db: SessionDep) -> MfaEnrolOut:
    """Mint a secret and recovery codes for the signed-in account.

    ⚠️ UNCONFIRMED ON PURPOSE. `confirmed_at` stays null until `/mfa/confirm`
    proves a code this secret generates, because a mistyped or half-scanned QR
    otherwise produces a perfectly healthy-looking row attached to an
    authenticator that cannot answer — an account locked out of itself by the
    act of securing it.

    ⚠️ AND IT REPLACES ANY EXISTING ENROLMENT, which is why re-enrolling is not
    a way to bypass anything: the caller already holds a session for this
    account. What it does mean is that a stray call costs somebody their working
    authenticator, so the console asks before sending it.
    """
    if not mfa.requires_mfa(user):
        raise HTTPException(
            status.HTTP_403_FORBIDDEN,
            "Two-factor authentication is for NOKVO staff accounts.",
        )

    try:
        secret, codes = await mfa.enrol(db, user)
    except RuntimeError as exc:
        # `enrol` refuses without an encryption key rather than storing a TOTP
        # secret in the clear. That is a server misconfiguration, not a bad
        # request, and it must not read as one.
        log.error("mfa enrolment unavailable: %s", exc)
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "Two-factor enrolment is unavailable. Tell your administrator.",
        ) from None

    return MfaEnrolOut(
        uri=mfa.provisioning_uri(secret, user.name),
        secret=secret,
        recovery_codes=codes,
    )


@router.post("/mfa/confirm", response_model=MfaStatusOut)
async def mfa_confirm(
    body: MfaConfirmRequest, user: CurrentUser, db: SessionDep
) -> MfaStatusOut:
    """Prove a code, completing enrolment.

    ⚠️ THE SAME PER-ACCOUNT LIMIT AS SIGN-IN. This route verifies codes against
    the same secret, so leaving it unlimited would simply move the guessing here.
    """
    if not await rate_allow(_MFA_ATTEMPTS, f"mfa:{user.id}", "codes"):
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS,
            "Too many codes tried. Wait a minute and try again.",
        )

    if not await mfa.verify(db, user, body.code):
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            "That code is not right. Check the clock on your phone and try the "
            "next one.",
        )

    # ⚠️ THE WINDOW CLOSES THE MOMENT IT IS NO LONGER NEEDED. Leaving it open
    # would keep a Google-alone path alive behind a now-working second factor,
    # which is the weaker of the two credentials outliving its reason to exist.
    if user.mfa_grace_ends_at is not None:
        user.mfa_grace_ends_at = None
        await db.commit()

    log.info("mfa: %s completed enrolment", user.name)
    return await mfa_status(user, db)


# ------------------------------------------------------------ facebook login
#
# ONE PROOF, AND NOTHING MORE. A verified Facebook identity resolves to a
# `users` row and mints a session cookie. It never sets `role` and never sets
# `restaurant_id`: a Facebook account that could grant either would make
# Meta's account-recovery flow into NOKVO's, and staff access would be one
# recovered profile away. Privilege stays where it was — `python -m
# app.promote`, or an ultraadmin in `/ultra`.


def _fail(exc: FacebookIdentityError) -> HTTPException:
    """Meta's refusals, translated for a page anyone can reach.

    DELIBERATELY UNLIKE `app/api/admin.py:_fail`, which passes Graph's message
    through verbatim. That console has an audience of NOKVO staff, where the
    exact refusal is the answer. This one is the public login page: the detail
    goes to the log, and the visitor gets a sentence that tells them what to do
    without telling an attacker which leg refused or whether an account exists.
    """
    log.warning("facebook sign-in refused: %s", exc)

    if isinstance(exc, FacebookNotConfigured):
        return HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "Facebook sign-in isn't available right now.",
        )
    if exc.permanent:
        # A spent or expired code, a token for another app, a grant with no
        # user behind it. Retrying the same code cannot help; a fresh popup can.
        return HTTPException(
            status.HTTP_401_UNAUTHORIZED,
            "That Facebook sign-in didn't work. Please try again.",
        )
    return HTTPException(
        status.HTTP_502_BAD_GATEWAY,
        "Facebook didn't respond. Please try again in a moment.",
    )


async def _identify(code: str) -> FacebookIdentity:
    try:
        return await FacebookIdentityProvider().identify(code)
    except FacebookIdentityError as exc:
        raise _fail(exc) from None


async def _by_facebook_id(db: AsyncSession, facebook_user_id: str) -> User | None:
    result = await db.execute(
        select(User).where(User.facebook_user_id == facebook_user_id)
    )
    return result.scalar_one_or_none()


async def _account_for(db: AsyncSession, identity: FacebookIdentity) -> User:
    """The account this Facebook identity signs into. NEVER CREATES ONE.

    THIS USED TO CREATE ACCOUNTS AND MUST NOT AGAIN. When Facebook sign-in
    landed it made an unattached `owner` for any unrecognised id, on the
    reasoning that `/api/auth/signup` was already open to the world so refusing
    would protect nothing. That premise is gone: signup is deleted, and a
    restaurant's account is created only by the Embedded Signup that connects
    it (`app/identity/owner.py`). Re-adding creation here would quietly
    reinstate the open endpoint through a different door — anyone with a
    Facebook account could mint a `users` row again.

    THE MATCH IS ON THE ID AND ONLY THE ID. Falling back to "a NOKVO account
    with a similar name" — or to an email address, which is why
    `identity/facebook.py` does not even ask for one — is account takeover
    dressed as convenience: display names are chosen freely and changed at
    will, so anyone could call themselves "nokvo-staff" on Facebook and sign in
    as the superadmin of that name.

    THE REFUSAL NAMES NO ACCOUNT. It says this Facebook account is not linked
    to anything, which is true and useful, and stops there — whether some OTHER
    NOKVO account exists is not something a stranger gets to probe for.
    """
    found = await _by_facebook_id(db, identity.user_id)
    if found is None:
        log.info("facebook sign-in refused: unknown identity")
        raise HTTPException(
            status.HTTP_403_FORBIDDEN,
            "This Facebook account isn\u2019t linked to NOKVO Dine. Restaurant "
            "accounts are set up by your NOKVO rep when your WhatsApp is "
            "connected.",
        )
    return found


@router.get("/facebook/config", response_model=FacebookConfig)
async def facebook_config() -> FacebookConfig:
    """Served rather than baked into the frontend build.

    Same reasoning as `/api/admin/signup-config`: the test app and the
    production app are different ids, and moving between them should be a
    backend deploy, not a frontend rebuild with a NEXT_PUBLIC_* value in it.
    """
    return FacebookConfig(
        app_id=settings.whatsapp_app_id,
        graph_version=GRAPH_VERSION,
        scope=LOGIN_SCOPE,
        ready=bool(settings.whatsapp_app_id and settings.whatsapp_app_secret),
    )


@router.post("/facebook", response_model=UserOut)
async def facebook_login(
    body: FacebookCodeRequest, response: Response, db: SessionDep
) -> User:
    """Sign in with Facebook, creating the account on first arrival.

    ⚠️ REFUSED FOR STAFF. README §74 found this route minted a session for ANY
    linked account with no MFA gate at all — nothing here ever checked a
    second factor, unlike the Google path below. Latent rather than exploited
    (Facebook Login for Business cannot request `public_profile` on NOKVO's
    app in production, and nothing in the frontend calls this route), but
    reachable, and exactly the trap a second OAuth provider would have
    inherited by being written as a copy of it. Owners were never staff to
    begin with, so this changes nothing for the one audience that can actually
    use the route.
    """
    user = await _account_for(db, await _identify(body.code))
    if user.is_superadmin:
        raise HTTPException(
            status.HTTP_403_FORBIDDEN,
            "NOKVO staff sign in with Google. Use the \u201cContinue with "
            "Google\u201d button.",
        )
    _set_session_cookie(response, user.id)
    return user


# --------------------------------------------------------------- google login
#
# README §76. THE THIRD PROOF, AND THE ONLY ONE STAFF HAVE LEFT. It is not
# offered to restaurant owners at all — `_google_account_for` refuses any
# non-staff account, and there is no button for it on the owner's half of the
# login page. It never sets `role` and never sets `restaurant_id`, for the
# identical reason the Facebook block does not: privilege stays where it was,
# `python -m app.promote` or an ultraadmin in `/ultra`.


_GOOGLE_REFUSAL = (
    "This Google account isn\u2019t linked to a NOKVO staff account. Ask an "
    "UltraAdmin to provision it with `python -m app.promote --google-email`."
)


def _google_fail(exc: GoogleIdentityError) -> HTTPException:
    """Google's refusals, translated for a page anyone can reach.

    Same split `_fail` draws for Facebook, and the same reasoning: the detail
    goes to the log, and the visitor gets a sentence that tells them what to
    do without telling an attacker which leg refused.
    """
    log.warning("google sign-in refused: %s", exc)

    if isinstance(exc, GoogleNotConfigured):
        return HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "Google sign-in isn't available right now.",
        )
    if exc.permanent:
        return HTTPException(
            status.HTTP_401_UNAUTHORIZED,
            "That Google sign-in didn't work. Please try again.",
        )
    return HTTPException(
        status.HTTP_502_BAD_GATEWAY,
        "Google didn't respond. Please try again in a moment.",
    )


async def _google_identify(code: str) -> GoogleIdentity:
    try:
        return await GoogleIdentityProvider().identify(code)
    except GoogleIdentityError as exc:
        raise _google_fail(exc) from None


async def _by_google_sub(db: AsyncSession, google_sub: str) -> User | None:
    result = await db.execute(select(User).where(User.google_sub == google_sub))
    return result.scalar_one_or_none()


async def _google_account_for(db: AsyncSession, identity: GoogleIdentity) -> User:
    """The staff account this Google identity signs into. NEVER CREATES ONE.

    README §76. THREE STEPS, AND THE DOMAIN CHECK SITS IN EXACTLY ONE OF THEM.

    ⚠️ MATCH THE SUBJECT FIRST, WITH NO DOMAIN CHECK AT ALL. `google_sub` is
    what every sign-in after the first is checked against — stable, and scoped
    to NOKVO's own OAuth client. An account already bound is already staff; a
    later edit to `settings.staff_email_domains` — a typo, a domain dropped by
    mistake — must not lock out somebody who already proved themselves. §71.9
    and §74.5 both drew this line for a different switch: enforce on a
    guess and the failure mode is a lockout only production database access
    repairs.

    ⚠️ PROVISION BY EMAIL ONLY ONCE, AND THE DOMAIN CHECK LIVES HERE. An
    ultraadmin's entered address (`app/api/ultra.py:create_staff`,
    `python -m app.promote --google-email`) is a promise; the FIRST sign-in
    that matches it, for an account with no subject bound yet, redeems that
    promise — but only if the verified email is STILL on an allowed domain.
    Checking it at bind rather than at every return trip is deliberate: this
    is the one moment privilege is actually granted, so it is the one moment
    that must fail closed.

    THAT ORDER IS ALSO WHAT STOPS A REASSIGNED WORKSPACE ADDRESS FROM BEING A
    TAKEOVER. If the email query also matched a row whose `google_sub` is
    already set to somebody else's subject, a Workspace address recycled to a
    new hire would silently inherit the previous holder's console access.
    Filtering to `google_sub IS NULL` makes an already-bound row simply
    invisible to this path — rebinding it is `python -m app.promote` or
    `POST /api/ultra/staff/{id}/email`, deliberately acts a database holder or
    an ultraadmin takes, same trust boundary as minting one.

    ⚠️ NON-STAFF ARE REFUSED HERE TOO, with the SAME sentence whether no
    account matched at all, a matched one is not staff, or the domain refused
    a fresh bind. `_account_for`'s own docstring explains why for Facebook — a
    refusal that named the difference would let a stranger probe for which
    NOKVO accounts exist, or which domains this deployment trusts.
    """
    found = await _by_google_sub(db, identity.subject)

    if found is None and is_org_address(identity.email):
        result = await db.execute(
            select(User).where(
                User.google_email == identity.email,
                User.google_sub.is_(None),
            )
        )
        candidate = result.scalar_one_or_none()
        if candidate is not None and candidate.is_superadmin:
            candidate.google_sub = identity.subject
            try:
                await db.commit()
            except IntegrityError:
                await db.rollback()
                log.info("google sign-in refused: subject race on bind")
                raise HTTPException(status.HTTP_403_FORBIDDEN, _GOOGLE_REFUSAL) from None
            await db.refresh(candidate)
            log.info("user %s bound a google account", candidate.id)
            found = candidate

    if found is None or not found.is_superadmin:
        log.info("google sign-in refused: unknown or non-staff identity")
        raise HTTPException(status.HTTP_403_FORBIDDEN, _GOOGLE_REFUSAL)
    return found


@router.get("/google/config", response_model=GoogleConfig)
async def google_config() -> GoogleConfig:
    """Served rather than baked into the frontend build, same reasoning as
    `facebook_config` and `/api/admin/signup-config`."""
    return GoogleConfig(
        client_id=settings.google_client_id,
        scope="openid email profile",
        ready=bool(settings.google_client_id and settings.google_client_secret),
    )


@router.post("/google", response_model=UserOut)
async def google_login(
    body: GoogleCodeRequest, response: Response, db: SessionDep
) -> User | JSONResponse:
    """Sign in with Google. Staff only.

    ⚠️ TWO REQUESTS, NOT ONE, WHEN A CODE IS STILL OWED. A form that still had
    a password to check could answer "code needed" with a plain 428 and have
    the browser resubmit everything; that cannot work here, because Google's
    authorization code is single-use and already spent by the time somebody
    reaches for their phone. So this route proves identity, then EITHER sets a
    cookie (no second factor owed) OR hands back a 428 carrying a short-lived
    pending token and NO cookie — never both, and never a cookie before the
    second factor is satisfied. `POST /google/mfa` redeems that token for the
    session.
    """
    user = await _google_account_for(db, await _google_identify(body.code))

    decision = await mfa.gate(db, user)

    if decision is mfa.Gate.blocked:
        log.warning(
            "mfa: refused %s — staff, unenrolled, no grace window", user.name
        )
        raise HTTPException(
            status.HTTP_403_FORBIDDEN,
            "This account needs two-factor authentication and has not set it "
            "up. Ask an UltraAdmin to open an enrolment window for you.",
        )

    if decision is mfa.Gate.grace:
        log.warning(
            "mfa: %s signed in on a grace window expiring %s",
            user.name,
            user.mfa_grace_ends_at.isoformat() if user.mfa_grace_ends_at else "?",
        )

    if decision is not mfa.Gate.code_required:
        _set_session_cookie(response, user.id)
        return user

    return JSONResponse(
        status_code=status.HTTP_428_PRECONDITION_REQUIRED,
        content={"pending": create_mfa_pending_token(user.id)},
    )


@router.post("/google/mfa", response_model=UserOut)
async def google_mfa(
    body: GoogleMfaRequest, response: Response, db: SessionDep
) -> User:
    """The second step: redeem a pending token and a code for a session.

    ⚠️ THE PENDING TOKEN IS THE ONLY PROOF OF IDENTITY CARRIED FORWARD. It is
    never a session — `read_mfa_pending_token` refuses anything that is not
    THIS purpose-scoped token, including a real session cookie, by construction
    (`app/core/security.py`). Rate-limited on the SAME per-account budget
    `mfa_confirm` uses; this is verifying the identical secret, so a separate
    budget would just move the guessing here.
    """
    user_id = read_mfa_pending_token(body.pending)
    if user_id is None:
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED,
            "That sign-in has expired. Start again with Google.",
        )

    user = await db.get(User, user_id)
    if user is None or not user.is_superadmin:
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED,
            "That sign-in has expired. Start again with Google.",
        )

    if not await rate_allow(_MFA_ATTEMPTS, f"mfa:{user.id}", "codes"):
        log.warning("mfa: attempt limit reached for %s", user.name)
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS,
            "Too many codes tried. Wait a minute and try again.",
        )

    if not await mfa.verify(db, user, body.code):
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED, "That code is not right. Try the next one."
        )

    _set_session_cookie(response, user.id)
    return user


# ------------------------------------------------------- whatsapp sign-in
#
# HOW A RESTAURANT OWNER SIGNS IN. `restaurants.owner_phone` was captured for
# exactly this — its model comment says so — and it became the only option when
# the App Dashboard showed that this app's Facebook Login for Business
# configurations may only request business permissions. There is no
# identity-only Facebook login to build here (README §42).
#
# The code goes to the owner's own WhatsApp, on the platform the product
# already lives on. No Facebook account, no popup, no business permission, and
# it works on the phone in their hand.


@router.get("/whatsapp/config", response_model=WhatsAppLoginConfig)
async def whatsapp_login_config(db: SessionDep) -> WhatsAppLoginConfig:
    """Whether a code can actually be delivered on this deployment.

    False when the console should say so rather than offer a form that
    silently sends nothing — a sign-in that accepts a number and never arrives
    is the worst of the available failures.

    IT USED TO REQUIRE THE PLATFORM NUMBER and now does not, because sign-in no
    longer does: `app/identity/sender.py` falls back to the restaurant's own
    connected number, so a deployment with no NOKVO number of its own — which
    is every deployment so far — can still sign owners in.

    DELIBERATELY NOT AN ORACLE. Every fact here is about the deployment, not
    about any particular person: whether a template is named, and whether ANY
    restaurant has a live connection. Nothing a caller sends changes the
    answer, so this cannot be used to probe for a phone number. Whether the
    sender that eventually gets picked will succeed is not knowable without
    sending, and `request_whatsapp_code` deliberately keeps that outcome to
    itself.
    """
    if not settings.whatsapp_login_template:
        return WhatsAppLoginConfig(ready=False)

    if settings.platform_phone_number_id and settings.platform_access_token:
        return WhatsAppLoginConfig(ready=True)

    live = (
        await db.execute(
            select(WhatsAppAccount.id)
            .where(
                WhatsAppAccount.provider == ChannelProvider.meta_cloud,
                WhatsAppAccount.status.in_(ACTIVE),
                WhatsAppAccount.phone_number_id.is_not(None),
            )
            .limit(1)
        )
    ).first()
    return WhatsAppLoginConfig(ready=live is not None)


@router.post("/whatsapp/request", status_code=status.HTTP_202_ACCEPTED)
async def request_whatsapp_code(
    body: WhatsAppCodeRequest, db: SessionDep
) -> dict[str, object]:
    """Send a sign-in code, or quietly do nothing.

    THE RESPONSE IS IDENTICAL EITHER WAY, and that is the point. A 404 for an
    unknown number — or a different message, or a faster answer — turns this
    into an oracle for "which phone numbers run restaurants on NOKVO", which is
    precisely the list somebody would want in order to target them. Unknown
    number, rate-limited number, delivery failure: same 202, same body.

    202 rather than 200 because it is literally true: the code has been
    accepted for sending and the outcome is not known yet.
    """
    login = WhatsAppLogin(db)
    issued = await login.request(body.phone)

    if issued is not None:
        try:
            message_id, origin = await deliver(
                db, issued.record.restaurant_id, issued.record.phone, issued.code
            )
        except Exception as exc:  # noqa: BLE001 - never leaks to the caller
            # Recorded on the row, not raised. A refusal to send must not
            # become a different response from an unknown number.
            log.warning("whatsapp login: send refused: %s", exc)
            await login.accepted(issued.record, None, error=str(exc))
        else:
            # ACCEPTED, NOT DELIVERED. Graph returning 200 means queued; the
            # `statuses` webhook is what knows whether it arrived.
            await login.accepted(issued.record, message_id, sent_from=origin)

    return {
        "sent": True,
        "expires_in_minutes": int(CODE_TTL.total_seconds() // 60),
    }


# THE SENDER CHAIN LIVES IN `app/identity/sender.py`, and `_send_login_code`
# that used to stand here is gone with it.
#
# It hard-coded NOKVO's platform number as the only possible sender and its
# docstring argued the case well: one sender means one template, and a code
# sent from the restaurant's own broken connection cannot report that the
# connection is broken. Both arguments survive — `senders_for` still tries the
# platform number first.
#
# What did not survive is the assumption underneath them, that NOKVO HAS a
# number. It does not. The value configured here was a Meta test number stuck
# at `name_status: PENDING_REVIEW`, so every code this route ever issued was
# refused with 131037 and no owner has ever received one.


@router.post("/whatsapp/verify", response_model=UserOut)
async def verify_whatsapp_code(
    body: WhatsAppVerifyRequest, response: Response, db: SessionDep
) -> User:
    """Check a code and sign the owner in.

    Every refusal carries the same sentence. A caller learning that the code
    was wrong but the number was right has learned the number runs a
    restaurant, which is the thing `request` refuses to tell them.
    """
    try:
        user = await WhatsAppLogin(db).verify(body.phone, body.code)
    except WhatsAppLoginError as exc:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, str(exc)) from None

    _set_session_cookie(response, user.id)
    return user
