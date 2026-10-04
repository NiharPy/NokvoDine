"""The agreement, and evidence that the right person made it.

⚠️ THE POINT OF THIS TABLE IS WHO CLICKED, NOT THAT SOMEBODY DID. Onboarding
happens on a NOKVO rep's laptop with the owner standing beside them, and the
easy design — a checkbox the rep ticks — produces an assertion by NOKVO's own
employee that the counterparty agreed. That is not an agreement; it is NOKVO
attesting to itself, and it is worth exactly nothing in the one situation the
record exists for.

So acceptance happens on the OWNER'S OWN DEVICE, through a single-use link, and
what is recorded is what a dispute would actually ask about: which version, at
what time, from which address, in which browser.

⚠️ AND THE VERSION IS STORED, NOT DERIVED. Terms will be revised. A row that
said only "accepted" would silently come to mean "accepted the current terms",
which is a claim nobody made — the same reason `invoices` snapshots every field
it prints rather than joining to live rows.

⚠️ THE TOKEN IS HASHED, NEVER STORED. `app/self_delivery/tokens.py` sets the
rule and the reason: a link that reaches a phone over WhatsApp ends up in
backups and screenshots, so the database keeps only something to compare
against.
"""

from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import (
    BigInteger,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base, as_utc

#: The version a new restaurant must accept. Bumping this makes every existing
#: acceptance historical rather than invalid — see `app/api/terms.py`, which
#: decides what an out-of-date acceptance means.
#:
#: ⚠️ BUMPED TO v2 BY §124, AND THE OLD TEXT WAS NOT EDITED IN PLACE. Three
#: sentences in §4 stopped being true: "nothing is collected upfront" (the
#: first month is now taken at signup), "billed on the 1st" (the anchor is the
#: consent date), and the absence of any statement that service starts on
#: payment. Editing v1 would have changed what a past accepter agreed to, which
#: is the one thing a versioned agreement exists to prevent.
# v3 adds Cashfree diner collections and settlement authorisation (§132).
# v4 states THIS restaurant's own price and term, because a rep may now agree
# anything from ₹2,500 to ₹7,500 (§174) and v3 said "All plans are ₹7,500 per
# month" — a sentence that was false for every negotiated deal.
#
# ⚠️ **v4 IS THE FIRST VERSION THAT IS A TEMPLATE RATHER THAN A PAGE**, and the
# immutability rule is unchanged rather than bent: the FILE is still frozen, and
# what a restaurant agreed to is the version PLUS the figures rendered into it.
# `TermsAcceptance.monthly_paise` records those, so the document somebody signed
# can be reproduced exactly. Without it the record would name a template.
#
# v5 describes leaving, because README §182 made it something an owner can do
# alone. Three clauses move and all three are in the restaurant's favour:
# §12.1 stops a late cancellation renewing them for another term, §12.2 settles
# the remainder as ONE payment taken at cancellation rather than as monthly
# debits they would have to watch continue, and §12.3 releases their WhatsApp
# number back to them and states the 30-day deletion that now happens on its own.
#
# ⚠️ A CONTRACT THAT DID NOT MENTION THE AUTOMATIC DELETION WOULD BE THE WRONG
# HALF OF A PROMISE. The button is in the console either way; what §12.3 adds is
# that it is written down in the thing they signed.
#
# v6 states WHO PAYS THE ₹7.50, because §185 made that a choice the restaurant
# gets to make and v5 said flatly that "Diners pay … plus a ₹7.50 service charge
# … It is shown to the diner before they confirm." For a kitchen that elected to
# bear the fee, both halves of that sentence were false the moment the switch
# shipped — so this is not a rename with a new number on it, it is a clause the
# code had already outgrown.
#
# ⚠️ **THE CODE SHIPPED AHEAD OF THE CONTRACT, AND THAT IS THE THING TO NOT DO
# AGAIN.** The feature landed, the agreement still described the old world, and
# nothing failed — the same silence `c7e2b95f8d41` records about tax invoices,
# where `app/api/admin.py` and the deletion policy contradicted each other in
# writing for weeks. A published document is part of the surface a feature
# changes.
#
# It also renames the charge to the platform fee, matching what the bot and the
# console now call it (§186). v6 names the old term once, in its own
# what-changed note, so an owner comparing versions can see that one line was
# renamed rather than introduced.
#
# ⚠️ **BUMPING THIS MAKES EVERY EXISTING ACCEPTANCE HISTORICAL, SO EVERY
# RESTAURANT MUST RE-SIGN.** `app/billing/golive.py:terms_accepted` is
# version-sensitive by design, so until an owner accepts v6 their restaurant
# reads as un-accepted in the console and in `/api/ultra`. Kitchens already open
# STAY OPEN — `open_if_ready` only ever opens, and nothing anywhere sets
# `accepts_orders` false on a stale acceptance — but a kitchen not yet opened is
# gated until it signs. That cost was weighed and accepted: a contract that
# misdescribes who pays a charge is worth a re-signature.
#
# v7 states THE TWO FEE AMOUNTS, because §187 made a collection cheaper than a
# delivery and v6 said flatly that "NOKVO charges a ₹7.50 platform fee per
# order". That sentence was true of every order when it was written and false of
# every collection the day after.
#
# ⚠️ **AND THIS TIME THE CONTRACT SHIPPED WITH THE CODE**, which is the thing
# §186 recorded as the mistake to not repeat. v6 was published on 3 October and
# v7 replaces it the same day — two versions in one day is a strange-looking
# history and the alternative was an in-force agreement overstating NOKVO's fee
# by ₹2.50 on every collection taken under it.
#
# ⚠️ **AND THE RE-SIGNATURE IS THE SAME ONE v6 ALREADY ASKED FOR.** Bumping to
# v6 this morning had already made every existing acceptance historical, so every
# restaurant was going to be asked to sign again regardless; v7 changes WHICH
# document they sign, not whether they are asked. Any owner who accepted v6 in
# the hours between the two will be asked once more, which is the whole cost, and
# it shrinks the earlier this lands — which is why it landed the same day rather
# than being batched into the next revision.
#
# v8 states DINE-IN's commercial terms, because §190 made a table an order
# surface and v7 described a world with two fulfilment modes in it. Three
# sentences in §4.3 were about to become false for a kitchen taking dine-in
# orders: "a platform fee per order" (it is once per sitting), "you choose who
# pays it" (on dine-in the restaurant always does), and the order minimum, which
# the software stops applying to a table mid-meal.
#
# ⚠️ **THE "ONCE PER SITTING" UNIT IS THE SUBSTANTIVE CHANGE, NOT THE AMOUNT.**
# Every version from v1 to v7 charged per order, and §4.3 said so in those words
# — "flat, per order — not per item and not a percentage". A fee that covers a
# whole visit is a different commercial shape, and the clause now carries a
# `Charged` column so a reader can see which rows are which rather than having
# to infer it.
#
# ⚠️ **AND IT TAKES ONE CHOICE AWAY FROM THE RESTAURANT**, which no previous
# version has done. §185 gave them the choice of bearing the fee; on dine-in
# they always bear it, because a diner eating in a dining room must not be shown
# a platform fee on a bill a waiter brings them. That is a term rather than a
# setting, and v8 says so where the choice is described rather than in a footnote.
#
# Previous acceptances still point at their immutable original documents.
CURRENT_VERSION = "v8"


class TermsAcceptance(Base):
    """One restaurant's acceptance of one version."""

    __tablename__ = "terms_acceptances"

    __table_args__ = (
        # One acceptance per version per restaurant. Re-accepting the same
        # version is a no-op, not a second agreement.
        UniqueConstraint("restaurant_id", "version", name="uq_terms_version"),
        Index("ix_terms_acceptances_pending", "restaurant_id", "accepted_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)

    restaurant_id: Mapped[int] = mapped_column(
        ForeignKey("restaurants.id", ondelete="CASCADE"), index=True
    )

    #: Which text was agreed to. See the module docstring.
    version: Mapped[str] = mapped_column(String(8))

    # ------------------------------------------------------------- the link
    #
    # Minted when the rep starts onboarding, sent to the owner, spent once.
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    #: A link that lives forever is a link that gets forwarded. Short enough
    #: that it has to be used in the same sitting, which is the sitting the
    #: owner is actually present for.
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))

    # -------------------------------------------------------- the evidence
    #
    # ⚠️ ALL NULL UNTIL ACCEPTED, WHICH IS THE STATE THAT MATTERS. A row exists
    # from the moment the link is minted, so "the owner was asked and has not
    # answered" is a fact the console can show rather than an absence it has to
    # infer.
    accepted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    #: The address the acceptance came from. Recorded because it is the one
    #: piece of evidence that distinguishes the owner's phone from the rep's
    #: laptop — which is the entire reason for this design.
    accepted_ip: Mapped[str | None] = mapped_column(String(45))
    accepted_user_agent: Mapped[str | None] = mapped_column(String(300))

    #: Typed by the person accepting, alongside the tick. Not verified against
    #: anything and not treated as if it were — it is there so the record names
    #: a human, and so that typing it is a small deliberate act.
    accepted_name: Mapped[str | None] = mapped_column(String(120))

    #: The monthly price the agreement STATED when it was accepted, in paise,
    #: and the term it stated alongside it.
    #:
    #: ⚠️ **WITHOUT THESE THE RECORD NAMES A TEMPLATE, NOT A DOCUMENT.** From v4
    #: the agreement carries this restaurant's own figures, so "they accepted
    #: v4" no longer identifies what they read. These two columns plus the
    #: version reproduce the exact text — which is the whole standard this table
    #: is built to: what a dispute would actually ask about.
    #:
    #: ⚠️ **AND THEY ARE A SNAPSHOT, NOT A POINTER TO THE SUBSCRIPTION.** Reading
    #: the price off `subscriptions` at dispute time would answer with whatever
    #: it says THEN. A signature is evidence about a moment; it has to carry its
    #: own figures for the same reason `orders.unit_price_paise` is a snapshot
    #: rather than a join to the menu.
    #:
    #: NULL on every acceptance of v1–v3, which is correct: those documents
    #: quoted a fixed ₹7,500 and there was nothing per-restaurant to record.
    monthly_paise: Mapped[int | None] = mapped_column(BigInteger)
    term_months: Mapped[int | None] = mapped_column(Integer)

    #: The staff member who sent the link. Not the acceptor, and stored
    #: precisely so the two can never be confused.
    sent_by_user_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC)
    )

    @property
    def accepted(self) -> bool:
        return self.accepted_at is not None

    def live(self, *, now: datetime | None = None) -> bool:
        """Whether this link can still be used.

        An accepted row is not live — the link is spent. An expired one is not
        live either, and the two are different refusals to whoever opens it.
        """
        if self.accepted_at is not None:
            return False
        # `as_utc` because what a driver returns is the driver's decision, not
        # the column's — see its docstring; this is the third place that bit.
        return (now or datetime.now(UTC)) < as_utc(self.expires_at)
