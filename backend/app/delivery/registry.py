"""Which couriers a restaurant can dispatch to, right now.

RETURNS A LIST, AND THAT IS THE DIFFERENCE FROM THE OTHER TWO REGISTRIES.
`app/channels/registry.py` answers "who carries this tenant's messages" and
`app/catalog/registry.py` answers "who holds its catalog" — one each. This one
answers "who could carry this order", and a router that can only see one courier
is not a router.

RETURNS `[]` RATHER THAN A NULL OBJECT, following the catalog rather than the
channel. `app/catalog/registry.py:8-12` draws the line: "an unsendable message
must WAIT (so NullChannel raises a retryable error and the notification queues),
whereas an unsyncable catalog should simply not be attempted." A dispatch is the
second kind. An order with no available courier falls back to the restaurant's
own rider and the flat delivery fee; it must not sit in a queue waiting for a
courier that is never coming.

⚠️ TENANCY IS ENFORCED HERE, ONCE. Every query is scoped to `restaurant_id`, so
nothing downstream — the fan-out, the router, the dispatcher — can reach another
restaurant's courier account or its credentials. This is the same reason
`app/api/menu.py` scopes by tenant in one helper rather than at each call site.

⚠️ THE CIRCUIT BREAKER IS READ HERE, BEFORE ANY NETWORK CALL. A courier that has
failed repeatedly is not returned at all, so the fan-out never spends a request
discovering what the last six requests already established.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import crypto
from app.core.config import settings
from app.delivery.base import Courier
from app.delivery.fake import FakeCourier
from app.delivery.pidge import Pidge
from app.delivery.shadowfax import Shadowfax
from app.delivery.uber import UberDirect
from app.models.delivery import CourierAccount, CourierProvider

log = logging.getLogger("nokvo.delivery.registry")

#: Consecutive failures before a courier is taken out of rotation.
#:
#: Three, not one: a single timeout is a bad moment and taking a courier out for
#: it would make the whole fleet flap. Three in a row is a pattern.
FAILURES_BEFORE_OPEN = 3

#: How long it stays out. Long enough that a real outage is not re-probed every
#: few seconds, short enough that a recovered courier is back within one
#: dinner service.
COOLING = timedelta(minutes=10)


def _now() -> datetime:
    return datetime.now(UTC)


def build_courier(account: CourierAccount) -> Courier | None:
    """One account row into a live courier, or None if it cannot be used.

    PURE — no I/O, no database. Same split as `app/channels/registry.py:51`,
    which keeps the decision "what would this account become" testable without a
    session.

    ⚠️ CHECKED HERE, BEFORE ANY PROVIDER BRANCH. README §73: a provider absent
    from `settings.delivery_providers_enabled` never becomes a courier, no
    matter what `account.enabled` says or how good its credentials are — this
    is how Uber Direct comes out of rotation without deleting its adapter, its
    tests, or any account row someone already attached.
    """
    if account.provider.value not in settings.delivery_providers_enabled:
        return None

    if account.provider is CourierProvider.fake:
        return FakeCourier()

    if account.provider is CourierProvider.uber_direct:
        try:
            credentials = crypto.decrypt_json(account.credentials_encrypted) or {}
        except crypto.CredentialsUnavailable as exc:
            # A wrong or rotated key. Logged rather than raised: another courier
            # may still be usable, and a dispatch that fails because of an
            # unrelated key rotation is the coupling this list exists to break.
            log.warning(
                "courier uber_direct credentials unreadable for restaurant %s: %s",
                account.restaurant_id, exc,
            )
            return None
        return UberDirect(credentials, account.coverage or {})

    if account.provider is CourierProvider.pidge:
        try:
            credentials = crypto.decrypt_json(account.credentials_encrypted) or {}
        except crypto.CredentialsUnavailable as exc:
            log.warning(
                "courier pidge credentials unreadable for restaurant %s: %s",
                account.restaurant_id, exc,
            )
            return None
        return Pidge(credentials, account.coverage or {})

    if account.provider is CourierProvider.shadowfax:
        try:
            credentials = crypto.decrypt_json(account.credentials_encrypted) or {}
        except crypto.CredentialsUnavailable as exc:
            log.warning(
                "courier shadowfax credentials unreadable for restaurant %s: %s",
                account.restaurant_id, exc,
            )
            return None
        return Shadowfax(credentials, account.coverage or {})

    return None


async def all_funds_exhausted(
    db: AsyncSession, restaurant_id: int, *, now: datetime | None = None
) -> bool:
    """Whether every enabled account this restaurant has is on a funds hold.

    README §73. Deliberately separate from `couriers_for`'s filtering: a
    courier missing from that list is one `select_courier` reports as "no
    courier would take it", which the dispatcher treats as ground to give up
    on the delivery after enough attempts. A dry wallet must not do that — the
    same reasoning `wallet_service.can_dispatch` is checked for, above the
    attempt counter, in `dispatcher.py:_book`. `False` when there are no
    enabled accounts at all, which lets `_book` fall through to its normal
    "no courier would take it" path unchanged.
    """
    rows = (
        await db.execute(
            select(CourierAccount).where(
                CourierAccount.restaurant_id == restaurant_id,
                CourierAccount.enabled.is_(True),
            )
        )
    ).scalars().all()
    if not rows:
        return False
    when = now or _now()
    return all(account.funds_on_hold(now=when) for account in rows)


async def couriers_for(
    db: AsyncSession, restaurant_id: int
) -> list[tuple[CourierAccount, Courier]]:
    """Every courier this restaurant could use, with its account row.

    The account travels with the courier because the caller needs both: the
    courier to ask, and the row to record a failure against. Returning only the
    courier would mean looking the account up again to open a circuit.

    Four reasons a courier is not in the list, none of them an error:
      * the account is disabled — the restaurant has not agreed to use it;
      * its circuit is open — it has failed three times in a row;
      * the credentials key is unset, so nothing can be decrypted;
      * the provider has no client yet.
    """
    rows = (
        await db.execute(
            select(CourierAccount).where(
                CourierAccount.restaurant_id == restaurant_id,
                CourierAccount.enabled.is_(True),
            )
        )
    ).scalars().all()

    now = _now()
    out: list[tuple[CourierAccount, Courier]] = []

    for account in rows:
        if account.circuit_open(now=now):
            log.info(
                "courier %s skipped for restaurant %s: circuit open until %s",
                account.provider.value, restaurant_id, account.circuit_open_until,
            )
            continue

        if account.credentials_encrypted and not crypto.configured():
            # Same fail-closed rule as every other credential path: an unset key
            # means refuse, never plaintext and never "auth off".
            log.warning(
                "courier %s unusable for restaurant %s: credentials key unset",
                account.provider.value, restaurant_id,
            )
            continue

        courier = build_courier(account)
        if courier is None or not courier.configured:
            continue

        out.append((account, courier))

    return out


def record_failure(account: CourierAccount, *, now: datetime | None = None) -> None:
    """One more consecutive failure, and open the circuit at the threshold.

    WRITES TO THE ROW, NOT TO MEMORY. There is more than one replica; an
    in-process breaker is one each worker learns separately, so a courier that
    is down gets rediscovered once per process per cooling window. The caller
    commits.
    """
    account.consecutive_failures = (account.consecutive_failures or 0) + 1
    if account.consecutive_failures >= FAILURES_BEFORE_OPEN:
        account.circuit_open_until = (now or _now()) + COOLING
        log.warning(
            "courier %s circuit opened for restaurant %s after %d failures",
            account.provider.value,
            account.restaurant_id,
            account.consecutive_failures,
        )


def record_success(account: CourierAccount) -> None:
    """A working call closes the circuit and forgets the streak.

    Consecutive, not cumulative: a courier that fails twice a week and works the
    rest of the time is fine, and a counter that only ever went up would retire
    it eventually for no reason.
    """
    account.consecutive_failures = 0
    account.circuit_open_until = None


def persist_credentials(account: CourierAccount, courier: Courier) -> bool:
    """Write a refreshed OAuth token back to the account row. Caller commits.

    ⚠️ THIS IS WHAT MAKES THE THIRTY-DAY TOKEN ACTUALLY LAST THIRTY DAYS.
    `app/delivery/uber.py` cannot write to the database — no provider may — so
    it mutates its own copy of the credentials and raises a flag. Without this
    call the token is fetched fresh on every single request, which is the exact
    mistake Uber's own documentation warns about, and it would be invisible:
    everything still works, just with an extra round trip on every quote.

    Returns whether anything changed, so a caller can skip the commit.
    """
    if not getattr(courier, "credentials_changed", False):
        return False

    account.credentials_encrypted = crypto.encrypt_json(
        getattr(courier, "credentials", {}) or {}
    )
    courier.credentials_changed = False
    return True
