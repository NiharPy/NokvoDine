"""Login, logout, Facebook sign-in, and the current-user probe.

TWO PROOFS, ONE CLAIM, AND THEY ARE NOT OFFERED TO THE SAME PEOPLE.

    restaurant owners  ->  Facebook only
    NOKVO staff        ->  name and password

A restaurant's account is created by the Embedded Signup that connects them
(`app/identity/owner.py`), from the Facebook identity the owner proved at the
table. They never chose a password, there is no route that would let them, and
`login` refuses one even when it is correct. What a merchant can prove about
themselves is exactly what they proved to Meta.

Staff keep passwords deliberately. They are the people who fix a broken
deployment, and a wrong `WHATSAPP_APP_SECRET` that locked every human out of
the platform — including whoever would repair it — is not a failure mode worth
the tidiness of one login method.

THERE IS NO SIGNUP ROUTE. Owners get an account from onboarding; staff get one
from `python -m app.promote <name> --create`, which needs database access. An
open endpoint that mints console accounts serves neither and was, until this
file changed, the way anyone on the internet could create a row in `users`.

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
    hash_password,
    needs_rehash,
    read_mfa_pending_token,
    read_session_token,
    verify_password,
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
)
from app.identity.sender import deliver
from app.models import RecoveryCode, User, normalize_name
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
    LoginRequest,
    PasswordRequest,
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


async def _get_by_name(db: AsyncSession, name: str) -> User | None:
    result = await db.execute(select(User).where(User.name == normalize_name(name)))
    return result.scalar_one_or_none()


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


# THERE IS NO SIGNUP ROUTE, SINCE 2026-08-27.
#
# It created a name-and-password account for anyone who asked, and its comment
# recorded the vulnerability that had already been closed inside it: attaching
# a stranger to the only restaurant. What remained afterwards was an
# unauthenticated endpoint that could create `users` rows which — now that
# owners sign in with Facebook and staff are minted by `app.promote` — nobody
# could ever sign into.
#
# Owners:  created by `POST /api/admin/restaurants/onboard`, from the Facebook
#          identity proved during Embedded Signup. See `app/identity/owner.py`.
# Staff:   `python -m app.promote <name> --create --superadmin`, which requires
#          database access — the same trust boundary that mints the first one.
#
# The deleted route's real lesson is kept because it is still true of every
# route here: signup used to call `_sole_restaurant_id()`, attaching each new
# account to the only restaurant whenever exactly one existed. On a
# one-restaurant deployment — which is every deployment before the first sales
# week — any stranger who knew the hostname received a working session for a
# real restaurant: its orders, and with them every diner's phone number; its
# menu and prices; its WhatsApp connection. Demonstrated against this
# application on 2026-08-23, not theorised. Attaching an account is an explicit
# act by somebody who already has authority, and nothing in this file does it.


@router.post("/login", response_model=UserOut)
async def login(body: LoginRequest, response: Response, db: SessionDep) -> User:
    user = await _get_by_name(db, body.name)

    # Runs against a dummy hash when there's no such user, so the timing
    # doesn't reveal which names exist.
    if not verify_password(body.password, user.password_hash if user else None):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Incorrect name or password")

    assert user is not None  # verify_password can only pass with a real user

    # THE PASSWORD WAS RIGHT AND THIS STILL REFUSES, for a restaurant account.
    #
    # Checked AFTER verification on purpose. Refusing earlier — on the name
    # alone — would answer "is this account staff?" to anyone who typed a name,
    # turning the login form into a directory of NOKVO employees. Whoever gets
    # this far already knew the password to an account they own.
    #
    # In practice an owner will not see this at all: accounts made by
    # onboarding have no password, so they fail verification above. It catches
    # the accounts that predate the rule, which is exactly what it is for.
    if not user.is_superadmin:
        raise HTTPException(
            status.HTTP_403_FORBIDDEN,
            "Restaurant accounts sign in with Facebook. Use the "
            "\u201cContinue with Facebook\u201d button.",
        )

    # ⚠️ README §74. CHECKED HERE — AFTER THE PASSWORD, LIKE THE STAFF CHECK
    # ABOVE, FOR THE SAME REASON: refusing on the name alone would answer "is
    # this account staff, and has it moved to Google?" to anyone who typed a
    # name. Whoever reaches this line already knew a working password; telling
    # them the door has moved costs nothing further.
    #
    # Not the migration's job — `staff_google_only` starts False and is flipped
    # by an operator only once `python -m app.promote --audit` shows every
    # staff row bound. See `app/core/config.py`.
    if settings.staff_google_only:
        raise HTTPException(
            status.HTTP_403_FORBIDDEN,
            "NOKVO staff sign in with Google now. Use the \u201cContinue with "
            "Google\u201d button.",
        )

    # ⚠️ THE SECOND FACTOR, AND IT IS CHECKED HERE — AFTER THE PASSWORD, BEFORE
    # THE COOKIE. Both halves of that placement matter. Checking earlier would
    # answer "does this account exist, is it staff, and does it have MFA?" to
    # anyone who typed a name, for the same reason the staff check above sits
    # where it does. Checking later would mean a session already existed.
    await _require_second_factor(db, user, body.code)

    if needs_rehash(user.password_hash):
        user.password_hash = hash_password(body.password)
        await db.commit()

    _set_session_cookie(response, user.id)
    return user


async def _require_second_factor(
    db: AsyncSession, user: User, code: str | None
) -> None:
    """Refuse unless this account has satisfied MFA, or has a window open.

    ⚠️ 428 RATHER THAN 401 FOR "CODE NEEDED", because the two mean different
    things to the form in front of the person. A 401 says the credentials were
    wrong and the password field should be cleared; 428 says the credentials
    were RIGHT and one more thing is needed. Collapsing them would have the
    browser tell somebody their correct password was incorrect.
    """
    decision = await mfa.gate(db, user)

    if decision is mfa.Gate.not_required:
        return

    if decision is mfa.Gate.blocked:
        # ⚠️ NOT RECOVERABLE BY THE PERSON HOLDING THE PASSWORD, ON PURPOSE.
        # This is the state the grace window exists to keep rare, and the way
        # out is another human — an ultraadmin granting a window, or
        # `python -m app.mfa enrol` from a machine with database access.
        log.warning("mfa: refused %s — staff, unenrolled, no grace window", user.name)
        raise HTTPException(
            status.HTTP_403_FORBIDDEN,
            "This account needs two-factor authentication and has not set it "
            "up. Ask an UltraAdmin to open an enrolment window for you.",
        )

    if decision is mfa.Gate.grace:
        # The password alone is enough, and the console will say so loudly.
        log.warning(
            "mfa: %s signed in on a grace window expiring %s",
            user.name,
            user.mfa_grace_ends_at.isoformat() if user.mfa_grace_ends_at else "?",
        )
        return

    # Gate.code_required
    if not code:
        raise HTTPException(
            status.HTTP_428_PRECONDITION_REQUIRED,
            "Enter the six-digit code from your authenticator app.",
        )

    # ⚠️ RATE-LIMITED PER ACCOUNT, NOT PER CLIENT. Six digits is a million
    # guesses, and `client_key` — which every other limit in the system keys on
    # — is an address an attacker rotates for free. The account is the thing
    # being attacked, so the account is the thing that gets the budget.
    if not await rate_allow(_MFA_ATTEMPTS, f"mfa:{user.id}", "codes"):
        log.warning("mfa: attempt limit reached for %s", user.name)
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS,
            "Too many codes tried. Wait a minute and try again.",
        )

    if not await mfa.verify(db, user, code):
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED, "That code is not right. Try the next one."
        )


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
async def me(user: CurrentUser) -> User:
    return user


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
    # would keep a password-only path alive behind a now-working second factor,
    # which is the weaker of the two credentials outliving its reason to exist.
    if user.mfa_grace_ends_at is not None:
        user.mfa_grace_ends_at = None
        await db.commit()

    log.info("mfa: %s completed enrolment", user.name)
    return await mfa_status(user, db)


def _staff_only(user: User) -> None:
    """Account self-service is a staff feature. Owners have nothing to manage.

    THIS CLOSES A LOCKOUT I OPENED. Owners sign in with Facebook and `login`
    refuses them a password, so an owner allowed to set one would gain a
    credential nothing accepts — and then be allowed to unlink Facebook,
    because `unlink` only checks that *a* password exists. The result is an
    account with one unusable proof and no way in at all, recoverable only from
    the database.

    So the rule is drawn one level up, at who may manage an account rather than
    at each operation: a restaurant's identity is managed by the Embedded
    Signup that created it, and by nothing else. Staff keep every control,
    since a password is genuinely their way in.
    """
    if not user.is_superadmin:
        raise HTTPException(
            status.HTTP_403_FORBIDDEN,
            "Restaurant accounts sign in with Facebook, and it is managed by "
            "your NOKVO rep. There is nothing to change here.",
        )


@router.put("/password", response_model=UserOut)
async def set_password(
    body: PasswordRequest, user: CurrentUser, db: SessionDep
) -> User:
    """Set or change this account's password.

    EXISTS BECAUSE `unlink_facebook` PROMISES IT. That route refuses to remove
    the last way into an account and tells the caller to set a password first;
    without somewhere to do that, the refusal would be a dead end rather than
    an instruction, and a Facebook-only account could never leave Facebook.

    THE CURRENT PASSWORD IS REQUIRED WHENEVER THERE IS ONE. A session alone
    must not be enough to overwrite a password that exists: a borrowed cookie
    expires, while a changed password locks the owner out of their own console.
    An account with no password has nothing to re-prove, and its session was
    itself minted by Facebook a moment ago, so it may simply set one.
    """
    _staff_only(user)

    if user.has_password:
        if not body.current_password:
            raise HTTPException(
                status.HTTP_400_BAD_REQUEST, "Enter your current password."
            )
        if not verify_password(body.current_password, user.password_hash):
            raise HTTPException(
                status.HTTP_401_UNAUTHORIZED, "That current password is not right."
            )

    user.password_hash = hash_password(body.new_password)
    await db.commit()
    await db.refresh(user)
    log.info("user %s set a password", user.id)
    return user


# ------------------------------------------------------------ facebook login
#
# THE SECOND PROOF, AND NOTHING MORE. A verified Facebook identity resolves to
# a `users` row and mints the same session cookie a password would. It never
# sets `role` and never sets `restaurant_id`: a Facebook account that could
# grant either would make Meta's account-recovery flow into NOKVO's, and staff
# access would be one recovered profile away. Privilege stays where it was —
# `python -m app.promote`, or a superadmin in the admin console.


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
    linked account with no MFA gate at all — `_require_second_factor` has
    exactly one other call site, inside password `login`, and this route never
    called it. Latent rather than exploited (Facebook Login for Business
    cannot request `public_profile` on NOKVO's app in production, and nothing
    in the frontend calls this route), but reachable, and exactly the trap a
    second OAuth provider would have inherited by being written as a copy of
    it. Owners were never staff to begin with, so this changes nothing for the
    one audience that can actually use the route.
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


@router.post("/facebook/link", response_model=UserOut)
async def link_facebook(
    body: FacebookCodeRequest, user: CurrentUser, db: SessionDep
) -> User:
    """Attach a Facebook account to the one already signed in.

    WITHOUT THIS, THE BUTTON IS A TRAP for exactly the people most likely to
    press it. A rep whose account was made with a password and then promoted
    with `app.promote` would click "Continue with Facebook", land in a
    brand-new unattached `owner` row, and reasonably conclude that their staff
    access had been revoked. Linking is how an existing account — with its role
    and its restaurant — gains the second proof.

    The session is the authority for WHICH account: it is never named in the
    body, so there is no parameter to point at somebody else's row.
    """
    _staff_only(user)

    identity = await _identify(body.code)

    if user.facebook_user_id == identity.user_id:
        return user  # Idempotent: linking what is already linked is not an error.

    if user.facebook_user_id is not None:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            "This account is already linked to a different Facebook account. "
            "Unlink that one first.",
        )

    holder = await _by_facebook_id(db, identity.user_id)
    if holder is not None:
        # Which account holds it is deliberately not named. The caller has
        # proved they control the Facebook account, not that they should be
        # told about a NOKVO account they are not signed into.
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            "That Facebook account is already linked to another NOKVO account.",
        )

    user.facebook_user_id = identity.user_id
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            "That Facebook account is already linked to another NOKVO account.",
        ) from None

    await db.refresh(user)
    log.info("user %s linked a facebook account", user.id)
    return user


@router.delete("/facebook/link", response_model=UserOut)
async def unlink_facebook(user: CurrentUser, db: SessionDep) -> User:
    """Detach Facebook, provided something is left to sign in with.

    REFUSING THE LAST PROOF IS THE POINT. An account created through the button
    has no password, and unlinking it would leave a row nobody can ever
    authenticate as — recoverable only by somebody with database access, which
    is not a support flow, it is an incident. The console offers to set a
    password first; until then this says no.
    """
    _staff_only(user)

    if user.facebook_user_id is None:
        raise HTTPException(
            status.HTTP_409_CONFLICT, "This account has no Facebook account linked."
        )
    if not user.has_password:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            "Set a password first — unlinking now would leave no way to sign in.",
        )

    user.facebook_user_id = None
    await db.commit()
    await db.refresh(user)
    log.info("user %s unlinked their facebook account", user.id)
    return user


# --------------------------------------------------------------- google login
#
# README §74. THE THIRD PROOF, AND HOW STAFF SIGN IN NOW. Unlike Facebook, this
# is not offered to restaurant owners at all — `_google_account_for` refuses
# any non-staff account, and there is no button for it on the owner's half of
# the login page. It never sets `role` and never sets `restaurant_id`, for the
# identical reason the Facebook block does not: privilege stays where it was,
# `python -m app.promote` or a superadmin in the admin console.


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

    ⚠️ MATCH THE SUBJECT FIRST, PROVISION BY EMAIL ONLY ONCE. `google_sub` is
    what every sign-in after the first is checked against — stable, and scoped
    to NOKVO's own OAuth client. `google_email` is a promise an ultraadmin made
    in advance (`python -m app.promote --google-email`); the FIRST sign-in that
    matches it, for an account with no subject bound yet, redeems that promise
    and binds the subject. Every sign-in after that ignores the email entirely.

    THAT ORDER IS WHAT STOPS A REASSIGNED WORKSPACE ADDRESS FROM BEING A
    TAKEOVER. If the email query also matched a row whose `google_sub` is
    already set to somebody else's subject, a Workspace address recycled to a
    new hire would silently inherit the previous holder's console access.
    Filtering to `google_sub IS NULL` makes an already-bound row simply
    invisible to this path — rebinding it is `python -m app.promote`,
    deliberately a database-access act, same trust boundary as minting an
    ultraadmin.

    ⚠️ NON-STAFF ARE REFUSED HERE TOO, with the SAME sentence whether no
    account matched at all or a matched one is not staff. `_account_for`'s own
    docstring explains why for Facebook — a refusal that named the difference
    would let a stranger probe for which NOKVO accounts exist.
    """
    found = await _by_google_sub(db, identity.subject)

    if found is None:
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
        staff_google_only=settings.staff_google_only,
    )


@router.post("/google", response_model=UserOut)
async def google_login(
    body: GoogleCodeRequest, response: Response, db: SessionDep
) -> User | JSONResponse:
    """Sign in with Google. Staff only.

    ⚠️ TWO REQUESTS, NOT ONE, WHEN A CODE IS STILL OWED. The password flow
    answers "code needed" with a 428 and has the browser resubmit the whole
    form; that cannot work here, because Google's authorization code is
    single-use and already spent by the time somebody reaches for their phone.
    So this route proves identity, then EITHER sets a cookie (no second factor
    owed) OR hands back a 428 carrying a short-lived pending token and NO
    cookie — never both, and never a cookie before the second factor is
    satisfied. `POST /google/mfa` redeems that token for the session.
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
    (`app/core/security.py`). Rate-limited on the SAME per-account budget the
    password flow's second factor uses; this is verifying the identical
    secret, so a separate budget would just move the guessing here.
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
