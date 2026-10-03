"""A tax invoice, frozen at the moment it was issued.

⚠️ THIS IS A SNAPSHOT, NOT A VIEW, AND THAT IS THE WHOLE REASON THE TABLE
EXISTS. Everything on an invoice can already be derived from `orders`,
`order_items` and `restaurants` — and deriving it would be a bug. A dish
renamed, a price corrected, a `tax_rate` updated, a restaurant that changed its
registered address: every one of those would silently rewrite a document that
has already been handed to a diner and may already have been filed with a
return. A tax invoice is a record of what was supplied and charged on one day,
and a record that changes is not a record.

So every field a document prints is copied here at issue and read back
verbatim. Nothing on this table is ever recomputed, and `app/invoicing/`
contains no code that updates a row after it is written.

⚠️ THE NUMBER IS A COMPLIANCE ARTEFACT, NOT AN ID. Rule 46(b) requires a
consecutive serial number, unique within a financial year, per supplier. That
makes three things true that an ordinary autoincrement would not give:

    it restarts at 1 each financial year      1 April to 31 March
    it is per RESTAURANT, not per platform    each supplier has its own series
    a gap is a defect                         allocated inside the transaction

`uq_invoice_series` is what enforces the last one — two concurrent issues cannot
take the same number, and the loser retries rather than skipping.

⚠️ CGST AND SGST, NEVER IGST. For restaurant service the place of supply is
where the food is served, so supplier and place of supply share a state by
construction and the supply is always intra-state. There is deliberately no
`igst_paise` column: an unreachable branch invites somebody to make it
reachable.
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
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.db import Base


class Invoice(Base):
    """One issued document. Immutable after insert."""

    __tablename__ = "invoices"

    __table_args__ = (
        # ⚠️ THE CONSECUTIVE SERIES, ENFORCED BY THE DATABASE. Two workers
        # completing two orders in the same millisecond must not be able to
        # issue the same number; one of them loses the insert and retries with
        # the next. Application-side allocation alone cannot promise this.
        UniqueConstraint(
            "restaurant_id",
            "financial_year",
            "number",
            name="uq_invoice_series",
        ),
        # One document per order, forever. A second issue for an order already
        # invoiced is a duplicate tax document, which is worse than an error.
        UniqueConstraint("order_id", name="uq_invoice_order"),
        Index("ix_invoices_restaurant_year", "restaurant_id", "financial_year"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)

    #: ⚠️ **NULLABLE, AND `SET NULL` RATHER THAN `CASCADE`, BECAUSE THIS
    #: DOCUMENT OUTLIVES THE RESTAURANT IT NAMES.** GST requires the record for
    #: up to 8 years and `app/legal/restaurant-deletion/v1.md` §4.1 promises
    #: restaurants exactly that in writing; until README §182 the cascade broke
    #: that promise every time a tenant was deleted.
    #:
    #: It works only because this table is a snapshot: the supplier fields
    #: below are copied at issue, so a row with no `restaurant_id` still names
    #: its own supplier, GSTIN and address. Nulling this loses a join, not a
    #: fact.
    restaurant_id: Mapped[int | None] = mapped_column(
        ForeignKey("restaurants.id", ondelete="SET NULL"), index=True
    )
    #: ⚠️ **`SET NULL` TOO, AND FOR A REASON THAT IS EASY TO MISS.** `orders`
    #: cascades from `restaurants`, so leaving this as CASCADE would destroy
    #: the invoice through the ORDER the moment a restaurant was deleted —
    #: undoing the retention on the line above by a second path. README §182.
    #:
    #: Safe because every line is a snapshot: `InvoiceLine.description` is "the
    #: description as it stood, NOT a foreign key to the dish". The document
    #: does not need the order to still exist to be complete.
    order_id: Mapped[int | None] = mapped_column(
        ForeignKey("orders.id", ondelete="SET NULL")
    )

    #: The consecutive serial within `financial_year`, starting at 1.
    number: Mapped[int] = mapped_column(Integer)
    #: "2026-27". Stored rather than derived from `issued_at` so that the series
    #: a number belongs to survives any later change to how the year is worked
    #: out — a document must not be able to move between series.
    financial_year: Mapped[str] = mapped_column(String(7))

    issued_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC)
    )
    #: When the food was actually supplied. Normally the same day as `issued_at`
    #: and kept separate because they are different facts, and the document
    #: prints both.
    supplied_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))

    # ----------------------------------------------- the supplier, as it was
    #
    # Copied, not joined. A restaurant that later corrects its registered
    # address must not retroactively alter what this document said.
    supplier_legal_name: Mapped[str] = mapped_column(String(160))
    supplier_trade_name: Mapped[str] = mapped_column(String(120))
    supplier_address: Mapped[str] = mapped_column(String(400))
    supplier_gstin: Mapped[str] = mapped_column(String(15))
    supplier_state_code: Mapped[str] = mapped_column(String(2))

    # ---------------------------------------------- the recipient, as it was
    #
    # ⚠️ UNREGISTERED RECIPIENT, WHICH IS EVERY DINER HERE. Rule 46 requires a
    # recipient's name and address only above ₹50,000 for an unregistered
    # buyer — far above any food order — so the name is carried when it is
    # known and the address is the delivery address that was actually used.
    # No recipient GSTIN column: a diner ordering dinner is not claiming input
    # credit, and a field nothing can fill is a field somebody fills wrongly.
    recipient_name: Mapped[str | None] = mapped_column(String(120))
    recipient_address: Mapped[str | None] = mapped_column(String(400))

    # ------------------------------------------------------------- the money
    #
    # ⚠️ PAISE, LIKE EVERY OTHER AMOUNT IN THIS SYSTEM (README §5). And these
    # are what was CHARGED, never what a rate applied today would produce.
    taxable_paise: Mapped[int] = mapped_column(BigInteger)
    cgst_paise: Mapped[int] = mapped_column(BigInteger)
    sgst_paise: Mapped[int] = mapped_column(BigInteger)
    #: Carried on its own line because it is charged and, today, untaxed —
    #: see `app/invoicing/service.py` and README §65.
    delivery_paise: Mapped[int] = mapped_column(BigInteger, default=0)

    #: ⚠️ NOKVO'S FEE, ON A DOCUMENT ISSUED IN THE RESTAURANT'S NAME. This
    #: invoice carries the restaurant's GSTIN and its legal name, so anything
    #: inside `taxable_paise` is turnover THEY declare. The platform fee is
    #: NOKVO AI LLP's income, collected alongside — so it sits in its own
    #: column, prints
    #: as its own labelled line, and is never added to the taxable value.
    #:
    #: Putting it in the wrong place would overstate a restaurant's revenue and
    #: put a third party's income inside their GST return.
    service_paise: Mapped[int] = mapped_column(BigInteger, default=0)
    total_paise: Mapped[int] = mapped_column(BigInteger)

    #: The combined rate that produced the two halves, e.g. 5.0 for 2.5+2.5.
    #: Stored so a document can print "GST 5%" without dividing money to find
    #: out, and so a later change to `restaurants.tax_rate` cannot restate it.
    tax_rate_percent: Mapped[float] = mapped_column()

    lines: Mapped[list["InvoiceLine"]] = relationship(
        back_populates="invoice",
        cascade="all, delete-orphan",
        order_by="InvoiceLine.id",
    )


class InvoiceLine(Base):
    """One line of the supply, frozen with it."""

    __tablename__ = "invoice_lines"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    invoice_id: Mapped[int] = mapped_column(
        ForeignKey("invoices.id", ondelete="CASCADE"), index=True
    )

    #: The description as it stood, NOT a foreign key to the dish. The dish may
    #: be renamed, re-priced or deleted; the line may not change.
    description: Mapped[str] = mapped_column(String(300))
    #: SAC for the restaurant service, or the item's own HSN when it is a good.
    #: Resolved at issue so the fallback is recorded rather than re-decided.
    hsn_sac: Mapped[str] = mapped_column(String(8))
    qty: Mapped[int] = mapped_column(Integer)
    #: Unit price INCLUDING any option surcharges, matching what was billed —
    #: `order_items.line_total_paise` is the authority, not `price_paise`.
    unit_paise: Mapped[int] = mapped_column(BigInteger)
    line_paise: Mapped[int] = mapped_column(BigInteger)

    invoice: Mapped[Invoice] = relationship(back_populates="lines")
