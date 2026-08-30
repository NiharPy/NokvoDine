"""One-time sign-in codes, sent to a restaurant owner's WhatsApp.

WHY A PHONE AND NOT AN ACCOUNT. The code is requested before anybody is
identified — the whole point is that the caller has not proved who they are
yet — so the row is keyed by the number it was sent to. Which account that
becomes is decided at verification, from `restaurants.owner_phone`, and never
from anything the caller said.

THE CODE IS NOT STORED. `code_hash` is an HMAC keyed with the app's secret, so
a database read does not hand somebody a live code. That is a smaller claim
than it sounds: six digits is a million possibilities and an offline attacker
with the secret could walk it in moments. What actually protects a code is on
this row too — a short expiry and a hard attempt limit — and the hash is there
so a leaked backup is not also a leaked login.

Argon2 would be the reflex and is the wrong tool: `verify_password`'s cost is
tuned to make guessing a human-chosen password expensive, and paying it on
every one of six attempts against a six-digit code buys nothing that
`max_attempts` has not already bought.
"""

from datetime import UTC, datetime

from sqlalchemy import DateTime, ForeignKey, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base


class LoginCode(Base):
    __tablename__ = "login_codes"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)

    # E.164 digits, no '+', matching `restaurants.owner_phone`. Indexed because
    # every request and every verification looks a row up by it.
    phone: Mapped[str] = mapped_column(String(20), index=True)

    # Resolved when the code was issued, so verification does not have to trust
    # a phone number the caller sends a second time.
    restaurant_id: Mapped[int] = mapped_column(
        ForeignKey("restaurants.id", ondelete="CASCADE"), index=True
    )

    code_hash: Mapped[str] = mapped_column(String(64))

    # Short. A sign-in code that outlives the conversation it was sent in is a
    # standing key sitting in somebody's chat history.
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)

    # Counted up, and the row dies at the limit. This — not the hash — is what
    # makes a six-digit code safe to send.
    attempts: Mapped[int] = mapped_column(Integer, default=0)

    # Set the moment a code succeeds, so the same code cannot be replayed by
    # somebody reading over a shoulder.
    consumed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    # Meta's id for the outbound message, and the ONLY way to match a delivery
    # status back to the code it belongs to. Statuses arrive minutes later on a
    # webhook that carries this id and nothing else identifying — no phone
    # number we could look up, no code.
    message_id: Mapped[str | None] = mapped_column(String(128), index=True)

    # WHAT ACTUALLY HAPPENED TO THE MESSAGE, in three states rather than two.
    #
    # `accepted_at` is set when Graph returns 200. That means "queued", NOT
    # "delivered" — the distinction that cost an hour on 2026-08-27, when a
    # WABA with no currency configured accepted every send and dropped all of
    # them. The same lesson as README §2's subscription read-back: an
    # acknowledgement is not evidence.
    #
    # `delivered_at` is set only by a `delivered` status webhook, which is the
    # provider telling us it reached the handset.
    #
    # `last_error` carries the failure Meta reports, in its own words, because
    # they are addressed to whoever has to fix it — "your WhatsApp Business
    # account currency is not configured" is an instruction and nothing we
    # could paraphrase would be more useful.
    accepted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    delivered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    failed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_error: Mapped[str | None] = mapped_column(String(500))

    # WHICH NUMBER SENT IT — 'platform' or 'restaurant'. There is more than one
    # possible sender since 2026-08-28 (`app/identity/sender.py`), and the two
    # fail for unrelated reasons: the platform number fails for the whole
    # deployment at once, a restaurant's number fails for one restaurant. A
    # column that says which turns "why did this owner get no code" from a
    # Graph excavation into a query.
    sent_from: Mapped[str | None] = mapped_column(String(16))

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC), index=True
    )
