"""The agreement: showing it, and recording who accepted it.

⚠️ THE OWNER ACCEPTS, ON THE OWNER'S OWN DEVICE, AND THAT IS THE WHOLE DESIGN.
Onboarding happens on a NOKVO rep's laptop with the owner standing beside them.
The easy build — a checkbox the rep ticks — produces a record saying NOKVO's own
employee asserted that the counterparty agreed. In the one situation this record
exists for, that is worth nothing: it is NOKVO attesting to itself.

So the rep's screen shows a link and a QR, the owner opens it on their phone, and
what gets stored is what a dispute would actually ask about — which version, at
what time, from which address, in which browser, under whose typed name.

⚠️ THESE ROUTES ARE UNAUTHENTICATED BY NECESSITY. The owner has no console
account yet — accounts are created by the Embedded Signup that happens later in
onboarding, and even then owners sign in with Facebook. The token IS the
authorisation, which is why it is 32 random bytes, hashed at rest, single-use
and short-lived. Same shape and same reasoning as the rider and tracker links.

⚠️ AND THEY ARE RATE-LIMITED. An unauthenticated route that looks up a token is
a route somebody can guess at. The token space makes guessing hopeless, but the
limit is what makes that true of the SERVER as well as of the arithmetic.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, Field
from sqlalchemy import select

from typing import Annotated

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.db import as_utc, get_session
from app.core.ratelimit import SlidingWindow, client_key, limiter
from app.models import Restaurant, TermsAcceptance
from app.billing import golive
from app.core.money import rupees
from app.models.subscription import Subscription
from app.models.terms import CURRENT_VERSION
from app.self_delivery import tokens

log = logging.getLogger("nokvo.terms")

#: How long the owner has to open the link. Long enough to cover "my phone is in
#: the car", short enough that it has to happen in the sitting the rep is
#: present for — which is the sitting somebody can explain the document in.
LINK_TTL = timedelta(hours=24)

#: Generous for a person reading a contract on a phone, restrictive for anything
#: enumerating tokens.
_LOOKUPS = SlidingWindow(limit=30, window=60.0)

SessionDep = Annotated[AsyncSession, Depends(get_session)]

router = APIRouter(prefix="/api/terms", tags=["terms"])


# ------------------------------------------------------------------ the text


#: The figures v4 leaves blank. ⚠️ A CLOSED SET, CHECKED AFTER EVERY RENDER —
#: see `_fill`. A placeholder nobody filled is not a cosmetic defect in a
#: contract: it is `{{monthly}}` on the screen of somebody typing their name to
#: agree to it.
_PLACEHOLDERS = ("monthly", "term", "contract")


def _months(count: int) -> str:
    return f"{count} month" if count == 1 else f"{count} months"


def _fill(markdown: str, subscription: "Subscription | None") -> str:
    """Put this restaurant's own numbers into the agreement.

    ⚠️ **A VERSION IS STILL IMMUTABLE; IT IS NOW A TEMPLATE RATHER THAN A PAGE.**
    `app/models/terms.py` states the rule this has to keep: editing a published
    version "would have changed what a past accepter agreed to, which is the one
    thing a versioned agreement exists to prevent". v4 does not edit itself — it
    leaves three blanks, and what a restaurant agreed to is the version PLUS the
    figures that went into it. That is why `TermsAcceptance.monthly_paise`
    exists: without it the record names a template and the agreed document could
    not be reproduced.

    ⚠️ **WITH NO SUBSCRIPTION IN HAND THE BLANKS ARE FILLED DESCRIPTIVELY, NOT
    LEFT OUT.** `GET /api/terms` is public on purpose — "a contract a restaurant
    is asked to sign should be readable before they are asked, and by their
    lawyer, without a token" — and it has no restaurant. It gets the shape of
    the deal, which is what is true of the document in the abstract. Both fills
    are the same template; there is no second document.

    ⚠️ **THE PUBLIC FILL NO LONGER NAMES A FIGURE (§248), AND THAT IS A
    DELIBERATE LOSS.** It used to read "between ₹2,500 and ₹7,500", which was
    the only place on any public surface where the ceiling still appeared after
    the landing page dropped it — `/terms` is linked from the footer of `/` and
    is not in `DISALLOW`, so a crawler reaches it. A prospective restaurant
    reading the contract before signing now learns the SHAPE of the deal but
    not its size, and has to ask. That is the instruction, and it is worth
    knowing it is a real reduction in what an unsigned reader can evaluate.

    ⚠️ **ONLY THIS BRANCH CHANGED. NO SIGNED AGREEMENT IS AFFECTED.** The
    `subscription is not None` path still fills real figures from the
    restaurant's own row, and a past acceptance is still reproduced exactly
    from `TermsAcceptance.monthly_paise`. The template file is untouched, so
    the immutability rule above is kept rather than bent.
    """
    if subscription is not None:
        months = subscription.term_months or 1
        values = {
            "monthly": rupees(subscription.monthly_paise),
            "term": _months(months),
            "contract": rupees(subscription.monthly_paise * months),
        }
    else:
        values = {
            "monthly": "the amount agreed with you",
            "term": "the term you choose",
            "contract": "the full value of the term",
        }

    for name in _PLACEHOLDERS:
        markdown = markdown.replace("{{" + name + "}}", values[name])

    # ⚠️ FAIL CLOSED, AND LOUDLY. A blank this did not know about would reach an
    # owner as literal braces in a contract. A 503 sends them to their rep; a
    # rendered `{{whatever}}` gets signed.
    if "{{" in markdown:
        log.error("terms %s left a placeholder unfilled", CURRENT_VERSION)
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "The agreement could not be prepared. Tell your NOKVO rep.",
        )
    return markdown


def _document(subscription: "Subscription | None" = None) -> tuple[str, str]:
    """The current agreement, as (version, markdown).

    ⚠️ READ FROM THE REPOSITORY, NOT FROM THE DATABASE. The terms are code: they
    are reviewed, diffed and versioned with everything else, and a copy in a
    table would be a second definition that could drift from the one anybody
    reviewed. `app/legal/terms/v{n}.md` is the only source.

    ⚠️ AND IT LIVES INSIDE THE PACKAGE, NOT AT THE REPOSITORY ROOT, BECAUSE IT
    HAS TO SHIP. It was `docs/terms/` first, which read better in a directory
    listing and did not survive contact with the image: the Dockerfile copies
    `backend/` to `/app/`, so a file at the repository root is simply not there
    — and the path arithmetic that resolved correctly from a checkout
    (`parents[3]` = repo root) resolved to `/` inside the container. Every test
    passed, because tests run from the checkout. The live stack returned 503.

    Anchoring on this module's own directory removes both failures at once:
    there is no root to be wrong about, and a file inside the package is a file
    inside the image.
    """
    path = Path(__file__).resolve().parent.parent / "legal" / "terms" / f"{CURRENT_VERSION}.md"
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError:  # pragma: no cover - a packaging error, not a runtime one
        log.exception("terms document missing at %s", path)
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "The agreement could not be loaded. Tell your NOKVO rep.",
        ) from None

    # Strip the YAML front matter — it is metadata for us, not for the reader.
    if raw.startswith("---"):
        _, _, rest = raw.partition("---")
        _, _, raw = rest.partition("---")
    return CURRENT_VERSION, _fill(raw.strip(), subscription)


class TermsOut(BaseModel):
    version: str
    markdown: str


class AgreementOut(BaseModel):
    """What the owner's phone shows."""

    version: str
    markdown: str
    restaurant_name: str
    #: Which plan they are agreeing to, named so the agreement is about
    #: something concrete rather than about terms in the abstract.
    plan_code: str | None = None
    already_accepted: bool = False


class AcceptIn(BaseModel):
    #: Typed by the person accepting. Not verified against anything, and not
    #: treated as if it were — it is here so the record names a human and so
    #: that accepting is a deliberate act rather than one tap.
    name: str = Field(min_length=2, max_length=120)


class AcceptedOut(BaseModel):
    version: str
    accepted_at: datetime
    restaurant_name: str


@router.get("", response_model=TermsOut)
async def current_terms() -> TermsOut:
    """The agreement as it stands. Public, and deliberately readable by anyone.

    A contract a restaurant is asked to sign should be readable before they are
    asked, and by their lawyer, without a token.
    """
    version, markdown = _document()
    return TermsOut(version=version, markdown=markdown)


# ------------------------------------------------------------- the token link


def link_for(token: str) -> str:
    """The URL the owner opens. Same origin as the tracker and rider links."""
    return f"{settings.public_base_url.rstrip('/')}/a/{token}"


async def mint(
    db: SessionDep, restaurant: Restaurant, *, sent_by_user_id: int | None
) -> tuple[str, TermsAcceptance]:
    """A fresh acceptance link for this restaurant. Returns the plaintext ONCE.

    ⚠️ ONE LIVE LINK PER RESTAURANT PER VERSION. Re-minting REPLACES rather than
    adds: two live links would mean revoking one revoked nothing, and it would
    also make "was this accepted?" a question with two possible rows behind it.
    """
    existing = await db.scalar(
        select(TermsAcceptance).where(
            TermsAcceptance.restaurant_id == restaurant.id,
            TermsAcceptance.version == CURRENT_VERSION,
        )
    )
    if existing is not None and existing.accepted:
        # Already agreed. Nothing to re-send, and re-sending would invite
        # somebody to overwrite a signature that already exists.
        return "", existing

    token = tokens.mint()
    if existing is None:
        existing = TermsAcceptance(
            restaurant_id=restaurant.id, version=CURRENT_VERSION
        )
        db.add(existing)
    existing.token_hash = tokens.fingerprint(token)
    existing.expires_at = datetime.now(UTC) + LINK_TTL
    existing.sent_by_user_id = sent_by_user_id
    await db.flush()
    return token, existing


async def _by_token(db: SessionDep, token: str) -> TermsAcceptance:
    row = await db.scalar(
        select(TermsAcceptance).where(
            TermsAcceptance.token_hash == tokens.fingerprint(token)
        )
    )
    if row is None:
        raise HTTPException(
            status.HTTP_404_NOT_FOUND,
            "This link is not valid. Ask your NOKVO rep to send a new one.",
        )
    return row


@router.get(
    "/{token}",
    response_model=AgreementOut,
    dependencies=[Depends(limiter(_LOOKUPS, "requests"))],
)
async def agreement(token: str, db: SessionDep) -> AgreementOut:
    """What the owner sees when they open the link."""
    row = await _by_token(db, token)
    restaurant = await db.get(Restaurant, row.restaurant_id)
    if restaurant is None:  # pragma: no cover - cascade removes the row with it
        raise HTTPException(status.HTTP_404_NOT_FOUND, "This link is not valid.")

    # ⚠️ AN EXPIRED LINK AND AN ALREADY-ACCEPTED ONE ARE DIFFERENT ANSWERS. Both
    # refuse the accept below, but one means "ask for a new link" and the other
    # means "you are done" — telling somebody to chase a rep when they have
    # already signed is a small cruelty and a support ticket.
    if not row.accepted and not row.live():
        raise HTTPException(
            status.HTTP_410_GONE,
            "This link has expired. Ask your NOKVO rep to send a new one.",
        )

    # ⚠️ THE SUBSCRIPTION IS LOADED BEFORE THE DOCUMENT NOW, BECAUSE THE
    # DOCUMENT DEPENDS ON IT. Since v4 the agreement states this restaurant's
    # own price and term; rendering first and looking the deal up afterwards
    # would show every owner the public range.
    subscription = await _subscription(db, restaurant.id)
    version, markdown = _document(subscription)
    return AgreementOut(
        version=version,
        markdown=markdown,
        restaurant_name=restaurant.name,
        plan_code=subscription.plan_code if subscription else None,
        already_accepted=row.accepted,
    )


@router.post(
    "/{token}/accept",
    response_model=AcceptedOut,
    dependencies=[Depends(limiter(_LOOKUPS, "requests"))],
)
async def accept(
    token: str, body: AcceptIn, request: Request, db: SessionDep
) -> AcceptedOut:
    """Record the acceptance, with the evidence that makes it one."""
    row = await _by_token(db, token)
    restaurant = await db.get(Restaurant, row.restaurant_id)
    if restaurant is None:  # pragma: no cover
        raise HTTPException(status.HTTP_404_NOT_FOUND, "This link is not valid.")

    if row.accepted:
        # ⚠️ NOT AN ERROR, AND NOT A SECOND SIGNATURE. Somebody double-tapping,
        # or re-opening the link out of a WhatsApp history, must not overwrite
        # the timestamp and address of the acceptance that actually happened.
        return AcceptedOut(
            version=row.version,
            # ⚠️ `as_utc` OR THE SAME FIELD SERIALISES TWO DIFFERENT WAYS. A
            # value just written in Python is aware and renders with a `Z`; the
            # same value read back is whatever the driver returns, and a naive
            # one renders without it. A client would then read the second as
            # local time — a silent hours-wide error on the one timestamp this
            # record exists to prove.
            accepted_at=as_utc(row.accepted_at),
            restaurant_name=restaurant.name,
        )

    if not row.live():
        raise HTTPException(
            status.HTTP_410_GONE,
            "This link has expired. Ask your NOKVO rep to send a new one.",
        )

    row.accepted_at = datetime.now(UTC)
    # The client address as the proxy chain actually reports it — `client_key`
    # already solved this, and `_client_address` refuses to store an answer that
    # would be a proxy rather than a person.
    row.accepted_ip = _client_address(request)
    row.accepted_user_agent = (request.headers.get("user-agent") or "")[:300]
    row.accepted_name = body.name.strip()

    # ⚠️ **THE FIGURES THE DOCUMENT STATED, SNAPSHOT AT THE MOMENT OF
    # SIGNATURE.** Since v4 the agreement carries this restaurant's own price
    # and term, so the version alone no longer identifies what was read — see
    # `TermsAcceptance.monthly_paise`. Written from the same subscription the
    # renderer used, so the record and the page agree by construction rather
    # than by two lookups that could drift.
    #
    # None for a restaurant with no subscription row, which is the same
    # condition under which the page showed the public range: nothing
    # per-restaurant was stated, so nothing per-restaurant is recorded.
    subscription = await _subscription(db, restaurant.id)
    if subscription is not None:
        row.monthly_paise = subscription.monthly_paise
        row.term_months = subscription.term_months

    # ⚠️ THIS IS ONE OF THE TWO MOMENTS THE KITCHEN CAN OPEN, AND IT IS NO
    # LONGER SUFFICIENT ON ITS OWN. Acceptance used to be the whole gate.
    # Since §124 a restaurant must ALSO have paid once, so the condition lives
    # in `app/billing/golive.py` and both writers ask it rather than each
    # holding half of a two-term rule — which is how one of them ends up with
    # one term.
    #
    # Still flipped HERE, in the same transaction as the acceptance, so the
    # original guarantee survives intact: there is no state where a restaurant
    # is serving and has not agreed. `golive.open_if_ready` never writes False,
    # so nothing on this path can shut a kitchen either.
    if row.version == CURRENT_VERSION:
        await golive.open_if_ready(db, restaurant, accepted=True)

    await db.commit()

    log.info(
        "terms %s accepted for restaurant %s by %r",
        row.version, restaurant.id, row.accepted_name,
    )
    return AcceptedOut(
        version=row.version,
        accepted_at=as_utc(row.accepted_at),
        restaurant_name=restaurant.name,
    )


def _client_address(request: Request) -> str | None:
    """The accepting party's address, or None if we genuinely do not know.

    ⚠️ RECORDING A PROXY'S ADDRESS AS THE OWNER'S WOULD BE FALSE EVIDENCE, WHICH
    IS WORSE THAN NO EVIDENCE. `client_key` falls back to the immediate peer
    when `TRUST_PROXY_HEADERS` is off — correct for a rate limiter, where a
    shared bucket is a degraded limit — but this column exists to distinguish
    the OWNER'S PHONE from the REP'S LAPTOP, and Caddy's container address
    distinguishes nothing while looking like a real answer in a dispute.

    So a value that is one of our own proxies is stored as NULL. "We do not
    know" is honest and visibly incomplete; `172.19.0.4` presented as somebody's
    signature address is neither.

    ⚠️ THIS MAKES THE RECORD DEPEND ON `TRUST_PROXY_HEADERS`, which README §70
    already requires in production and which is deliberately off locally. If
    acceptances start arriving with no address, that setting is the thing to
    check — not this function.
    """
    from app.core.ratelimit import _from_trusted_proxy

    value = (client_key(request) or "").strip()
    if not value or value == "unknown" or _from_trusted_proxy(value):
        log.warning(
            "terms accepted with no usable client address — is "
            "TRUST_PROXY_HEADERS set? (README §70)"
        )
        return None
    return value[:45]


# ------------------------------------------------------------------- helpers


async def _subscription(db: SessionDep, restaurant_id: int):
    from app.models import Subscription

    return await db.scalar(
        select(Subscription).where(Subscription.restaurant_id == restaurant_id)
    )


async def accepted_version(db: SessionDep, restaurant_id: int) -> str | None:
    """The version this restaurant has accepted, if any.

    Used by the onboarding gate. Returns the version rather than a boolean so a
    restaurant on an OLD version is distinguishable from one that never agreed —
    they need different things said to them.
    """
    row = await db.scalar(
        select(TermsAcceptance)
        .where(
            TermsAcceptance.restaurant_id == restaurant_id,
            TermsAcceptance.accepted_at.is_not(None),
        )
        .order_by(TermsAcceptance.accepted_at.desc())
    )
    return row.version if row else None
