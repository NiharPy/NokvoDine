"""A diner's own order history, and the document for each order.

PUBLIC AND UNAUTHENTICATED, like `/r/` and `/t/`, and for the same reason: the
person opening it has no console account and never will. The token in the path
is the whole credential.

⚠️ THIS IS THE WIDEST TOKEN IN THE SYSTEM AND IT IS TREATED AS ONE.
`/t/<token>` opens one order. This opens EVERY order a phone number has ever
placed, at every restaurant — what they eat, when, where they live, and what
they spend. Four rules follow from that and none of them is optional:

  * **The token is signed, short-lived and single-purpose.**
    `app/platform_bot/links.py` argues the mechanism; an hour is the default,
    and the `aud` claim is what stops a console session cookie — signed with
    the same key — from ever opening this.
  * **A bad token, a forged token and an expired token are all 404.** One
    answer, because three would tell an unauthenticated caller which of them
    they had. Same rule as the rider's page.
  * **The token is never echoed back**, not in a response and not in a log.
    `wa_id` is not logged either: a phone number in a log file is the personal
    data this route exists to protect.
  * **Demo orders are excluded.** `is_demo` rows are seeded fiction, and a
    diner reading their own history must not find meals they never ate.

⚠️ IT IS DELIBERATELY CROSS-TENANT, WHICH ALMOST NOTHING HERE IS. Every other
read path is scoped by `RestaurantId` because one restaurant must never see
another's data. This is scoped by DINER, and the diner is the person asking —
so it is their own data crossing a boundary that was only ever there to protect
restaurants from each other. The scoping predicate is `Order.diner_wa_id`, and
it is the only one; there is no restaurant filter to forget.
"""

from __future__ import annotations

import logging
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.db import get_session
from app.core.ratelimit import SlidingWindow, limiter
from app.invoicing.service import document_number
from app.models import Invoice, Order, Restaurant
from app.platform_bot.links import read_history_token

log = logging.getLogger("nokvo.api.history")

router = APIRouter(prefix="/api/history", tags=["history"])

SessionDep = Annotated[AsyncSession, Depends(get_session)]

# The page loads once and a diner reads it. Anything hammering this is a broken
# client or somebody walking tokens, and neither deserves the throughput.
_LIMIT = SlidingWindow(limit=30, window=60.0)

#: How many orders one page carries. Generous enough that essentially nobody
#: reaches it, bounded so a heavy user cannot make the response unbounded.
MAX_ORDERS = 200


class HistoryLine(BaseModel):
    name: str
    qty: int
    line_paise: int


class HistoryOrder(BaseModel):
    code: str
    placed_at: str
    status: str
    restaurant_name: str
    restaurant_slug: str

    subtotal_paise: int
    tax_paise: int
    delivery_paise: int
    service_paise: int
    total_paise: int
    lines: list[HistoryLine]

    #: ⚠️ THE DOCUMENT'S IDENTITY, AND ITS ABSENCE IS MEANINGFUL. A number means
    #: a real tax invoice exists for this order. None means the supplier was
    #: not registered when it completed, or it completed before invoicing
    #: existed — either way the page offers an order receipt and says so,
    #: rather than a tax invoice it is not entitled to issue.
    invoice_number: str | None


class HistoryOut(BaseModel):
    orders: list[HistoryOrder]


class DocumentLine(BaseModel):
    description: str
    hsn_sac: str
    qty: int
    unit_paise: int
    line_paise: int


class DocumentOut(BaseModel):
    """A tax invoice, or an order receipt. `is_tax_invoice` says which.

    ⚠️ ONE SHAPE FOR BOTH, AND ONE FLAG, so a client cannot render a receipt
    with an invoice's heading by picking the wrong template. The fields a
    receipt cannot fill are null, and the flag is what the heading reads from.
    """

    is_tax_invoice: bool
    number: str | None
    issued_at: str | None
    supplied_at: str
    order_code: str

    supplier_legal_name: str
    supplier_trade_name: str
    supplier_address: str | None
    supplier_gstin: str | None
    supplier_state_code: str | None

    recipient_name: str | None
    recipient_address: str | None

    lines: list[DocumentLine]
    taxable_paise: int
    #: ⚠️ THE TOTAL TAX CHARGED, AND THE ONLY FIGURE A RECEIPT CAN HONESTLY
    #: SHOW. On a tax invoice it equals `cgst + sgst` exactly and the client
    #: prints the two halves; on a receipt there is no registration to split it
    #: under, so this is the single "Tax" line. Carried on both so that
    #: taxable + tax + delivery == total holds for either document — a receipt
    #: that did not add up would be worse than no receipt.
    tax_paise: int
    cgst_paise: int
    sgst_paise: int
    delivery_paise: int
    #: ⚠️ NOKVO'S FEE, ON A DOCUMENT IN THE RESTAURANT'S NAME. Its own field so
    #: a client renders it as its own attributed line and can never total it
    #: into the restaurant's taxable value.
    service_paise: int
    total_paise: int
    tax_rate_percent: float


async def _diner(token: str) -> str:
    """The `wa_id` this token opens, or 404.

    ⚠️ ONE FAILURE MODE. Expired, forged, truncated and never-existed are the
    same answer — anything else is an oracle. The diner is told what to do
    about it by the page, which offers the one remedy that always works: ask
    the bot for a new link.
    """
    wa_id = read_history_token(token)
    if not wa_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "That link is not valid.")
    return wa_id


async def _orders(db: AsyncSession, wa_id: str) -> list[Order]:
    return list(
        (
            await db.execute(
                select(Order)
                .where(
                    # The ONLY scoping predicate, and it is the whole access
                    # control for this route.
                    Order.diner_wa_id == wa_id,
                    # Seeded fiction. A diner must not find meals they never
                    # ate in their own history.
                    Order.is_demo.is_(False),
                )
                .options(selectinload(Order.items))
                .order_by(Order.created_at.desc())
                .limit(MAX_ORDERS)
            )
        )
        .scalars()
        .all()
    )


@router.get(
    "/{token}",
    response_model=HistoryOut,
    dependencies=[Depends(limiter(_LIMIT, "history"))],
)
async def history(db: SessionDep, token: str) -> HistoryOut:
    """Every order this diner has placed, newest first."""
    wa_id = await _diner(token)
    orders = await _orders(db, wa_id)
    if not orders:
        return HistoryOut(orders=[])

    # Two grouped reads rather than a lazy load per order: a diner with two
    # hundred orders would otherwise cost four hundred round trips on a page
    # that has no login in front of it.
    restaurants = {
        r.id: r
        for r in (
            await db.execute(
                select(Restaurant).where(
                    Restaurant.id.in_({o.restaurant_id for o in orders})
                )
            )
        )
        .scalars()
        .all()
    }
    invoices = {
        inv.order_id: inv
        for inv in (
            await db.execute(
                select(Invoice).where(
                    Invoice.order_id.in_({o.id for o in orders})
                )
            )
        )
        .scalars()
        .all()
    }

    return HistoryOut(
        orders=[
            HistoryOrder(
                code=order.code,
                placed_at=order.created_at.isoformat(),
                status=order.status.value,
                restaurant_name=(
                    restaurants[order.restaurant_id].name
                    if order.restaurant_id in restaurants
                    else "A restaurant"
                ),
                restaurant_slug=(
                    restaurants[order.restaurant_id].slug
                    if order.restaurant_id in restaurants
                    else ""
                ),
                subtotal_paise=order.subtotal_paise,
                tax_paise=order.tax_paise,
                delivery_paise=order.delivery_paise,
                service_paise=getattr(order, "service_paise", 0) or 0,
                total_paise=order.total_paise,
                lines=[
                    HistoryLine(
                        name=item.name,
                        qty=item.qty,
                        line_paise=item.line_total_paise,
                    )
                    for item in order.items
                ],
                invoice_number=(
                    document_number(invoices[order.id])
                    if order.id in invoices
                    else None
                ),
            )
            for order in orders
        ]
    )


@router.get(
    "/{token}/document/{code}",
    response_model=DocumentOut,
    dependencies=[Depends(limiter(_LIMIT, "history"))],
)
async def document(db: SessionDep, token: str, code: str) -> DocumentOut:
    """The tax invoice for one order — or the receipt, when there is no invoice.

    ⚠️ THE ORDER MUST BELONG TO THIS TOKEN'S DINER. The code alone is not a
    credential: order codes are short and human-quotable by design, so without
    this check a valid token for one diner would open any order in the system.
    A code that is not theirs is 404, indistinguishable from one that does not
    exist.
    """
    wa_id = await _diner(token)

    order = (
        await db.execute(
            select(Order)
            .where(
                Order.code == code,
                Order.diner_wa_id == wa_id,
                Order.is_demo.is_(False),
            )
            .options(selectinload(Order.items))
        )
    ).scalar_one_or_none()
    if order is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No such order.")

    invoice = await db.scalar(
        select(Invoice)
        .where(Invoice.order_id == order.id)
        .options(selectinload(Invoice.lines))
    )
    restaurant = await db.get(Restaurant, order.restaurant_id)

    if invoice is not None:
        # ⚠️ READ BACK VERBATIM, NEVER RECOMPUTED. This is the whole reason the
        # snapshot exists — see `app/models/invoice.py`. Nothing on this branch
        # touches `restaurant` or the menu.
        return DocumentOut(
            is_tax_invoice=True,
            number=document_number(invoice),
            issued_at=invoice.issued_at.isoformat(),
            supplied_at=invoice.supplied_at.isoformat(),
            order_code=order.code,
            supplier_legal_name=invoice.supplier_legal_name,
            supplier_trade_name=invoice.supplier_trade_name,
            supplier_address=invoice.supplier_address,
            supplier_gstin=invoice.supplier_gstin,
            supplier_state_code=invoice.supplier_state_code,
            recipient_name=invoice.recipient_name,
            recipient_address=invoice.recipient_address,
            lines=[
                DocumentLine(
                    description=line.description,
                    hsn_sac=line.hsn_sac,
                    qty=line.qty,
                    unit_paise=line.unit_paise,
                    line_paise=line.line_paise,
                )
                for line in invoice.lines
            ],
            taxable_paise=invoice.taxable_paise,
            tax_paise=invoice.cgst_paise + invoice.sgst_paise,
            cgst_paise=invoice.cgst_paise,
            sgst_paise=invoice.sgst_paise,
            delivery_paise=invoice.delivery_paise,
            service_paise=invoice.service_paise,
            total_paise=invoice.total_paise,
            tax_rate_percent=invoice.tax_rate_percent,
        )

    # ---- no invoice: an order receipt, derived and unnumbered
    #
    # ⚠️ NOT A LESSER TAX INVOICE — A DIFFERENT DOCUMENT. `is_tax_invoice` is
    # False, there is no number, and the GSTIN fields are null rather than
    # blank-filled, so nothing downstream can render this with an invoice's
    # heading. See `app/invoicing/service.py` on when this is the honest
    # artefact: an unregistered supplier, or an order that completed before
    # invoicing existed.
    return DocumentOut(
        is_tax_invoice=False,
        number=None,
        issued_at=None,
        supplied_at=(order.completed_at or order.created_at).isoformat(),
        order_code=order.code,
        supplier_legal_name=(restaurant.name if restaurant else "A restaurant"),
        supplier_trade_name=(restaurant.name if restaurant else "A restaurant"),
        supplier_address=(restaurant.delivery_area if restaurant else None),
        supplier_gstin=None,
        supplier_state_code=None,
        recipient_name=order.diner_name,
        recipient_address=order.delivery_address_text,
        lines=[
            DocumentLine(
                description=item.name,
                # ⚠️ NO HSN OR SAC ON A RECEIPT. Those are tax-invoice fields,
                # and printing one on a document that is not a tax invoice
                # would be the same false claim in smaller type.
                hsn_sac="",
                qty=item.qty,
                unit_paise=item.price_paise + (item.options_paise or 0),
                line_paise=item.line_total_paise,
            )
            for item in order.items
        ],
        taxable_paise=order.subtotal_paise,
        # The tax that was CHARGED, undivided. Without a registration there is
        # no CGST/SGST to claim, so the halves stay zero and the client prints
        # one "Tax" line — but the amount is still shown, because the diner
        # paid it and a receipt that hid it would not reconcile.
        tax_paise=order.tax_paise,
        cgst_paise=0,
        sgst_paise=0,
        delivery_paise=order.delivery_paise,
        service_paise=getattr(order, "service_paise", 0) or 0,
        total_paise=order.total_paise,
        tax_rate_percent=0.0,
    )
