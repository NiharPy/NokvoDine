"""Signing a restaurant owner in over WhatsApp.

WHY THIS AND NOT FACEBOOK. `restaurants.owner_phone` was captured for exactly
this — its own model comment says so: *"Captured by the rep during onboarding,
ahead of the login flow that will use it."* The rep records the owner's number
at the table, and the owner later signs in on the platform the whole product
already lives on, with no Facebook account, no popup and no business permission
requested.

It also became the only option. NOKVO Dine's Meta app carries Facebook Login
for Business, whose configurations may only request business permissions —
`public_profile` is not selectable — so there is no identity-only Facebook
sign-in to build. Confirmed against the App Dashboard on 2026-08-27.

THREE RULES, AND THEY ARE THE WHOLE SECURITY MODEL:

  * requesting a code says NOTHING about whether the number is known. Same
    response, same shape, every time;
  * a code expires in minutes and dies after a handful of wrong guesses,
    which is what makes six digits safe rather than the hash;
  * verification resolves the account from `restaurants.owner_phone`, never
    from a restaurant id the caller supplied.
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.identity.owner import suggest_name
from app.models import Restaurant, User, UserRole, normalize_name
from app.models.login_code import LoginCode

log = logging.getLogger("nokvo.identity.whatsapp")

#: Long enough to switch apps and read a message, short enough that a code left
#: in a chat history is not a standing key.
CODE_TTL = timedelta(minutes=10)

#: Wrong guesses before the code dies. Six digits and six tries is a one in
#: ~170,000 chance of a blind hit, which is the real protection here.
MAX_ATTEMPTS = 6

#: Codes per number per window. Stops the endpoint being used to send somebody
#: a hundred WhatsApp messages, which is abuse of the OWNER, not of NOKVO.
MAX_ACTIVE_CODES = 3
RESEND_WINDOW = timedelta(minutes=15)


def _now() -> datetime:
    return datetime.now(UTC)


def normalize_phone(raw: str) -> str:
    """Digits only, as `restaurants.owner_phone` stores them.

    A person typing their own number will include spaces, a `+`, maybe
    brackets. Refusing that would be correct and useless; the column's contract
    is digits, so this meets it rather than lecturing.
    """
    return "".join(c for c in str(raw) if c.isdigit())


def hash_code(code: str) -> str:
    """HMAC, keyed with the app secret. See `app/models/login_code.py`."""
    return hmac.new(
        settings.secret_key.encode(), code.encode(), hashlib.sha256
    ).hexdigest()


@dataclass(frozen=True, slots=True)
class Issued:
    """What `request` produced, for the caller to deliver.

    `code` is plaintext and exists only here, in memory, for the moment it
    takes to hand to the sender. It is never returned to an HTTP caller.
    """

    record: LoginCode
    code: str


class WhatsAppLoginError(RuntimeError):
    """Something the person can act on. The message reaches them."""


class WhatsAppLogin:
    def __init__(self, db: AsyncSession) -> None:
        self._db = db

    # --------------------------------------------------------------- request
    async def request(self, phone_raw: str) -> Issued | None:
        """Issue a code for this number, or quietly do nothing.

        RETURNS None FOR AN UNKNOWN NUMBER, and the route answers identically
        either way. A different response — a 404, a slower one, a different
        message — turns this endpoint into an oracle for "which phone numbers
        run restaurants on NOKVO", which is a list worth having if you want to
        target them.

        Also returns None when the number has already been sent its share of
        codes recently. Same silence, for the same reason.
        """
        phone = normalize_phone(phone_raw)
        if len(phone) < 8:
            return None

        restaurant = (
            await self._db.execute(
                select(Restaurant).where(Restaurant.owner_phone == phone)
            )
        ).scalar_one_or_none()
        if restaurant is None:
            log.info("whatsapp login requested for an unknown number")
            return None

        if await self._too_many(phone):
            log.warning("whatsapp login rate-limited for restaurant %s", restaurant.id)
            return None

        # Six digits, uniformly. `randbelow` rather than `randint` on a module
        # RNG: this is a credential, and the default RNG is not for credentials.
        code = f"{secrets.randbelow(1_000_000):06d}"

        record = LoginCode(
            phone=phone,
            restaurant_id=restaurant.id,
            code_hash=hash_code(code),
            expires_at=_now() + CODE_TTL,
        )
        self._db.add(record)
        await self._db.commit()
        await self._db.refresh(record)
        return Issued(record=record, code=code)

    async def _too_many(self, phone: str) -> bool:
        recent = (
            await self._db.execute(
                select(LoginCode).where(
                    LoginCode.phone == phone,
                    LoginCode.created_at > _now() - RESEND_WINDOW,
                )
            )
        ).scalars().all()
        return len(list(recent)) >= MAX_ACTIVE_CODES

    async def accepted(
        self, record: LoginCode, message_id: str | None, error: str | None = None
    ) -> None:
        """Record that Graph took the message — NOT that it arrived.

        THE TWO ARE DIFFERENT CLAIMS and conflating them cost an hour on
        2026-08-27: a WABA with no currency configured accepted every send with
        a 200 and dropped all of them, so the database showed a green tick for
        codes nobody ever received. Delivery is `record_status` below, driven
        by the webhook, which is the only party that actually knows.

        `message_id` is stored because it is the sole identifier the status
        webhook carries back — no phone number, no code, just the id.
        """
        if error is None:
            record.accepted_at = _now()
            record.message_id = message_id
            record.last_error = None
        else:
            record.failed_at = _now()
            record.last_error = error[:500]
        await self._db.commit()

    async def record_status(
        self, message_id: str, status: str, error: str | None = None
    ) -> bool:
        """Apply a delivery status from the webhook. Returns whether it matched.

        Meta reports `sent`, `delivered`, `read` and `failed`, and only two of
        them change anything here: `delivered` is the first honest evidence the
        code reached a handset, and `failed` is the reason a sign-in silently
        did not happen.

        `sent` is deliberately ignored. It means the same thing the 200 did.
        """
        record = (
            await self._db.execute(
                select(LoginCode).where(LoginCode.message_id == message_id)
            )
        ).scalar_one_or_none()
        if record is None:
            # Every outbound message produces statuses, and almost none of them
            # are login codes. Not finding one is the normal case.
            return False

        if status == "delivered":
            record.delivered_at = _now()
            record.last_error = None
        elif status == "failed":
            record.failed_at = _now()
            record.last_error = (error or "delivery failed")[:500]
            log.error(
                "login code for restaurant %s was not delivered: %s",
                record.restaurant_id, record.last_error,
            )
        else:
            return False

        await self._db.commit()
        return True

    # ---------------------------------------------------------------- verify
    async def verify(self, phone_raw: str, code: str) -> User:
        """Check a code and return the account it signs in. COMMITS.

        Every failure raises the SAME message. A caller who learns that the
        code was wrong but the number was right has learned the number runs a
        restaurant, which is the thing `request` refuses to tell them.
        """
        phone = normalize_phone(phone_raw)
        refusal = WhatsAppLoginError(
            "That code isn't right, or it has expired. Ask for a new one."
        )

        record = (
            await self._db.execute(
                select(LoginCode)
                .where(
                    LoginCode.phone == phone,
                    LoginCode.consumed_at.is_(None),
                    LoginCode.expires_at > _now(),
                    LoginCode.attempts < MAX_ATTEMPTS,
                )
                .order_by(LoginCode.created_at.desc())
            )
        ).scalars().first()

        if record is None:
            raise refusal

        # Counted BEFORE the comparison, and committed, so a caller who hangs
        # up mid-request has still spent the attempt. Counting afterwards makes
        # the limit optional for anybody willing to drop the connection.
        record.attempts += 1
        await self._db.commit()

        if not hmac.compare_digest(record.code_hash, hash_code(str(code).strip())):
            raise refusal

        record.consumed_at = _now()
        user = await self._account_for(record.restaurant_id)
        await self._db.commit()
        await self._db.refresh(user)
        log.info(
            "whatsapp login: restaurant %s signed in as user %s",
            record.restaurant_id, user.id,
        )
        return user

    async def _account_for(self, restaurant_id: int) -> User:
        """The restaurant's owner account, created on first sign-in.

        FROM THE RESTAURANT, NOT FROM THE CALLER. The code was issued against a
        restaurant resolved from `owner_phone`; nothing the caller sent at
        verification time chooses which account they land in.

        A restaurant onboarded before this flow existed has no owner account
        yet, so the first successful sign-in makes one — role `owner`, attached
        to that restaurant and to nothing else. It never touches a NOKVO staff
        account, for the same reason `provision_owner` refuses to.
        """
        existing = (
            await self._db.execute(
                select(User).where(
                    User.restaurant_id == restaurant_id,
                    User.role == UserRole.owner,
                )
            )
        ).scalars().first()
        if existing is not None:
            return existing

        restaurant = await self._db.get(Restaurant, restaurant_id)
        assert restaurant is not None  # the FK guarantees it

        for attempt in range(5):
            candidate = normalize_name(
                suggest_name(restaurant.slug, suffixed=attempt > 0)
            )
            clash = (
                await self._db.execute(select(User).where(User.name == candidate))
            ).scalar_one_or_none()
            if clash is not None:
                continue

            user = User(
                name=candidate,
                password_hash=None,
                restaurant_id=restaurant_id,
                role=UserRole.owner,
            )
            self._db.add(user)
            await self._db.flush()
            log.info(
                "whatsapp login created owner account %r for restaurant %s",
                candidate, restaurant_id,
            )
            return user

        raise WhatsAppLoginError("Could not sign you in just now. Please try again.")
