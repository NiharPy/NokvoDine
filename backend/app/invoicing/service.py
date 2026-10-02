"""Issuing a tax invoice for a completed order.

⚠️ TWO DOCUMENTS, AND ONLY ONE OF THEM IS A TAX INVOICE.

A tax invoice may be issued only by a registered supplier, and it must carry
that supplier's GSTIN, legal name and registered address (Rule 46). A
restaurant that has not given us those is not registered as far as this system
knows, and printing "Tax Invoice" over a blank GSTIN would be a false document —
worse than no document. So:

    the restaurant has a GSTIN     ->  a numbered TAX INVOICE, stored
    it does not                    ->  an ORDER RECEIPT, derived, unnumbered

The receipt carries the same figures and makes no tax-document claim. Nothing
about it is stored, because there is no series it belongs to and nothing about
it must stay frozen.

⚠️ ORDERS COMPLETED BEFORE THIS SHIPPED GET A RECEIPT TOO. Issuing invoices for
them now would either backdate documents into a financial period that may
already be filed, or number them into the current series with a supply date
months earlier. Both are worse than a receipt that says plainly what it is.

⚠️ DELIVERY IS NOT TAXED, AND THIS DOES NOT CHANGE THAT.
`app/cart/service.py:165` applies `tax_rate` to the SUBTOTAL only —
`total = subtotal + tax + delivery` — so a delivery charge carries no GST today.
Under GST a restaurant's own delivery charge is normally part of a composite
supply and attracts the same rate. **This module renders what was charged and
never restates it**, because changing that formula changes what diners are
billed and is a pricing decision, not a rendering one. It is recorded in README
§65 so somebody decides it rather than it drifting.

⚠️ THE SERVICE CHARGE IS NOT THE RESTAURANT'S TURNOVER. This document is issued
in the restaurant's name under their GSTIN, so `taxable_paise` is revenue they
declare. NOKVO's ₹7.50 per order rides on its own column and prints as its own
line, attributed to NOKVO AI LLP. Folding it into the taxable value would
overstate their turnover and file a third party's income in their return.

⚠️ CGST AND SGST, NEVER IGST. Restaurant service is supplied where the food is
served, so the place of supply and the supplier share a state by construction
and the supply is always intra-state. The rate splits in half. There is no IGST
branch anywhere in this package.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.invoicing.numbering import MAX_ATTEMPTS, financial_year, next_number
from app.models import Invoice, InvoiceLine, MenuItem, Order, Restaurant

#: Services provided by restaurants, cafes and similar eating facilities.
DEFAULT_SAC = "996331"

log = logging.getLogger("nokvo.invoicing")


@dataclass(frozen=True, slots=True)
class Split:
    """One tax amount, halved, with the remainder placed rather than lost."""

    cgst_paise: int
    sgst_paise: int


def split_tax(tax_paise: int) -> Split:
    """Halve the GST charged into its two components.

    ⚠️ AN ODD NUMBER OF PAISE CANNOT BE HALVED, and the difference has to go
    somewhere or the document does not add up. CGST takes the extra paisa —
    an arbitrary but FIXED choice, so the same order always produces the same
    document, and `cgst + sgst == tax` holds exactly for every input.
    """
    half = tax_paise // 2
    return Split(cgst_paise=tax_paise - half, sgst_paise=half)


def can_invoice(restaurant: Restaurant) -> bool:
    """Whether this supplier may issue a tax invoice at all.

    All three, not just the GSTIN: a document carrying a registration number
    without the legal name and address it belongs to is incomplete under Rule
    46, and an incomplete tax invoice is not a lesser document — it is one a
    recipient cannot rely on.
    """
    return bool(
        restaurant.gstin
        and restaurant.legal_name
        and restaurant.registered_address
    )


async def issue(
    db: AsyncSession, order: Order, restaurant: Restaurant
) -> Invoice | None:
    """Issue and store the tax invoice for a completed order.

    Returns None when the supplier is unregistered — the caller renders a
    receipt instead. Idempotent: an order already invoiced returns the document
    it already has, because a second tax invoice for one supply is a duplicate
    and not a correction.

    ⚠️ THE CALLER COMMITS. This adds to the session and flushes to take a
    number, so that issuing shares the transaction that completed the order —
    an order marked complete with no invoice, or an invoice for an order that
    rolled back, are both states worth making impossible.
    """
    existing = await db.scalar(
        select(Invoice)
        .where(Invoice.order_id == order.id)
        .options(selectinload(Invoice.lines))
    )
    if existing is not None:
        return existing

    if not can_invoice(restaurant):
        log.info(
            "order %s completed at an unregistered supplier; receipt only",
            order.code,
        )
        return None

    # ⚠️ THE HSN LIVES ON THE DISH, NOT THE ORDER LINE, and the dish may be
    # gone — `order_items.menu_item_id` is ON DELETE SET NULL so history
    # survives a deletion. One query for the whole order rather than a lazy
    # load per line, and a missing dish falls back to the restaurant's SAC,
    # which is the right answer for a meal anyway.
    codes = await _hsn_codes(db, order)

    year = financial_year(order.completed_at)
    split = split_tax(int(order.tax_paise or 0))
    # The percentage the two halves came from, kept for the document's "GST 5%"
    # line so it never has to divide money to find out.
    rate = Decimal(str(restaurant.tax_rate or 0)) * 100
    rate_percent = float(rate.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))

    for attempt in range(MAX_ATTEMPTS):
        invoice = Invoice(
            restaurant_id=restaurant.id,
            order_id=order.id,
            number=await next_number(db, restaurant.id, year),
            financial_year=year,
            supplied_at=order.completed_at,
            # Frozen here. See `app/models/invoice.py` on why none of this is a
            # join.
            supplier_legal_name=restaurant.legal_name,
            supplier_trade_name=restaurant.name,
            supplier_address=restaurant.registered_address,
            supplier_gstin=restaurant.gstin,
            supplier_state_code=restaurant.state_code or restaurant.gstin[:2],
            recipient_name=order.diner_name,
            recipient_address=order.delivery_address_text,
            # ⚠️ **THE TAXABLE VALUE IS NOT ALWAYS THE SUBTOTAL.** On a menu
            # whose prices already contain the GST, the subtotal IS the
            # tax-inclusive figure, so the taxable value is what is left
            # after the tax comes out — and `taxable + cgst + sgst` must
            # equal the line total on the face of the document.
            #
            # ⚠️ READ FROM THE ORDER, NEVER FROM THE RESTAURANT. The flag on
            # the restaurant is today's answer; `orders.tax_included` is
            # what was true when this money changed hands, and an issued
            # invoice must not restate itself because somebody flipped a
            # switch afterwards.
            taxable_paise=(
                int(order.subtotal_paise) - int(order.tax_paise or 0)
                if getattr(order, "tax_included", False)
                else int(order.subtotal_paise)
            ),
            cgst_paise=split.cgst_paise,
            sgst_paise=split.sgst_paise,
            delivery_paise=int(order.delivery_paise or 0),
            # ⚠️ THE DINER'S FEE, NOT NOKVO'S REVENUE. This document states what
            # this person was charged; a kitchen that bore the fee charged them
            # nothing for it, and printing ₹7.50 here would be a tax invoice
            # claiming money that never left their account — in the
            # RESTAURANT's name, under the RESTAURANT's GSTIN.
            service_paise=order.diner_fee_paise,
            total_paise=int(order.total_paise),
            tax_rate_percent=rate_percent,
        )
        for item in order.items:
            invoice.lines.append(
                InvoiceLine(
                    description=_describe(item),
                    # The item's own HSN when it is genuinely a good, else the
                    # restaurant's SAC. Resolved now so the document records
                    # which one applied rather than re-deciding on every read.
                    hsn_sac=codes.get(item.menu_item_id)
                    or restaurant.sac_code
                    or DEFAULT_SAC,
                    qty=item.qty,
                    unit_paise=item.price_paise + (item.options_paise or 0),
                    line_paise=item.line_total_paise,
                )
            )

        # ⚠️ A SAVEPOINT, NOT THE SESSION. A losing writer must undo its own
        # failed insert and NOTHING ELSE — a bare `db.rollback()` here would
        # also throw away the order-completion this is running inside, so a
        # collision on the invoice series would silently un-complete an order.
        try:
            async with db.begin_nested():
                db.add(invoice)
                # ⚠️ THE FLUSH IS WHERE THE NUMBER IS DECIDED, not
                # `next_number`. A concurrent issue that took the same serial
                # loses here, and the retry reads a maximum that now includes
                # theirs — so the loser takes the NEXT number rather than
                # leaving a gap.
                await db.flush()
        except IntegrityError:
            if attempt == MAX_ATTEMPTS - 1:
                log.exception(
                    "could not allocate an invoice number for order %s",
                    order.code,
                )
                raise
            continue

        log.info(
            "issued invoice %s/%s for order %s",
            year, invoice.number, order.code,
        )
        return invoice

    return None  # pragma: no cover - the loop either returns or raises


async def _hsn_codes(db: AsyncSession, order: Order) -> dict[int, str]:
    """`menu_item_id` -> its own HSN, for the few lines that have one.

    See `app/models/menu.py:hsn_code`: a meal is a service under the
    restaurant's SAC and this is almost always empty. Absent keys fall back at
    the call site.
    """
    ids = [i.menu_item_id for i in order.items if i.menu_item_id is not None]
    if not ids:
        return {}
    rows = (
        await db.execute(
            select(MenuItem.id, MenuItem.hsn_code).where(
                MenuItem.id.in_(ids), MenuItem.hsn_code.is_not(None)
            )
        )
    ).all()
    return {item_id: code for item_id, code in rows}


def _describe(item) -> str:
    """The line's description, options included.

    Options are part of what was supplied and part of what was charged
    (`line_total_paise` adds `options_paise`), so a line that named only the
    dish would show a price the description does not account for.
    """
    parts = [item.name]
    chosen = [str(v) for v in (item.options or {}).values() if v]
    if item.spice:
        parts.append(item.spice)
    parts.extend(chosen)
    return " · ".join(parts)[:300]


def document_number(invoice: Invoice) -> str:
    """What a human quotes back. "2026-27/0007"."""
    return f"{invoice.financial_year}/{invoice.number:04d}"
