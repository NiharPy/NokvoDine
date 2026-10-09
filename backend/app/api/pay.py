"""The page a diner lands on from WhatsApp to pay for their food.

⚠️ **THIS EXISTS BECAUSE CASHFREE HANDS BACK A SESSION, NOT A URL.**
`POST /orders` returns a `payment_session_id` meant for a browser SDK, and
WhatsApp needs something tappable. Cashfree's Payment Links API does return a
shareable URL — it was measured working — and was rejected for one reason: a
link mints its own order when paid, carrying an id that is not the `dk…` id the
webhook routes on. Choosing it would have meant guessing a routing key that
could only be confirmed by taking a real payment.

⚠️ **AND THE SESSION IS FETCHED ON EVERY LOAD, NEVER STORED.** Payment sessions
expire. A link sent to WhatsApp may be opened an hour later, from a different
device, or twice — so this asks Cashfree for the order's current session each
time rather than serving a stale one and showing a diner an error they cannot
act on.

⚠️ **NOTHING HERE DECIDES ANYTHING ABOUT MONEY.** It renders a page. The webhook
is the only thing that marks an order paid — the same rule the billing return
route follows, and for the same reason: a browser is not evidence.
"""

from __future__ import annotations

import html
import logging
from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, Depends
from fastapi.responses import HTMLResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.billing import cashfree
from app.core.config import settings
from app.core.db import as_utc, get_session
from app.core.money import rupees
from app.models.order import Order, OrderStatus

log = logging.getLogger("nokvo.api.pay")

router = APIRouter(prefix="/api/pay", tags=["payments"])


def _page(title: str, body: str, *, script: str = "") -> HTMLResponse:
    """One small self-contained page. No framework, no build step.

    ⚠️ EVERY INTERPOLATION IS ESCAPED BY ITS CALLER. The only values that reach
    here are an order code and an amount, both ours — but this page is public
    and unauthenticated, so it is written as though they were not.
    """
    return HTMLResponse(
        "<!doctype html><html lang=en><head><meta charset=utf-8>"
        '<meta name=viewport content="width=device-width,initial-scale=1">'
        f"<title>{title}</title>"
        "<style>body{font-family:system-ui,-apple-system,sans-serif;margin:0;"
        "display:grid;place-items:center;min-height:100vh;background:#faf9f7;"
        "color:#1c1b19;padding:24px}main{max-width:26rem;text-align:center}"
        "h1{font-size:1.25rem;margin:0 0 .5rem}p{color:#57534e;line-height:1.5}"
        "</style></head><body><main>" + body + "</main>" + script +
        "</body></html>"
    )


async def _pay_table(txnid: str, db: AsyncSession) -> HTMLResponse:
    """Open Cashfree's checkout for one table's bill.

    ⚠️ **NO PAYMENT WINDOW, UNLIKE AN ORDER'S.** `PAYMENT_WINDOW_MINUTES` exists
    because an unpaid delivery holds reserved portions somebody else wants, and
    sixty minutes later the stock comes back. A table's food has been eaten:
    there is nothing to release, so a bill that expired would only be a bill
    staff have to re-issue.

    ⚠️ **AND IT REVEALS NO LESS AND NO MORE THAN THE ORDER PAGE.** Same bargain:
    the link is forwardable, so anyone holding it can pay this table's bill and
    learn an amount. No items, no phone numbers, nothing to change.
    """
    from app.models.table import TableSitting

    sitting = await db.scalar(
        select(TableSitting).where(TableSitting.settlement_txnid == txnid)
    )
    if sitting is None:
        return _page("Not found", "<h1>We couldn't find that bill</h1>"
                     "<p>The link may be out of date. Send a message on "
                     "WhatsApp and we'll sort it out.</p>")
    if sitting.settled_at is not None:
        return _page("Already done", "<h1>This one's settled</h1>"
                     "<p>Your table's bill has been paid. Thanks!</p>")

    try:
        body = await cashfree.get_order(txnid)
        session = str(body.get("payment_session_id") or "")
    except cashfree.CashfreeError:
        log.exception("could not read table bill %s for payment", txnid)
        session = ""

    if not session:
        return _page("Try again", "<h1>The payment page didn't open</h1>"
                     "<p>Nothing has been charged. Ask the restaurant to send "
                     "the bill again.</p>")

    amount = html.escape(rupees(int(sitting.settled_paise or 0)))
    mode = "production" if settings.cashfree_mode == "production" else "sandbox"
    return _page(
        f"Pay {amount}",
        f"<h1>Your table</h1><p>Opening a secure payment page for "
        f"<b>{amount}</b>…</p><p id=e></p>",
        script=(
            '<script src="https://sdk.cashfree.com/js/v3/cashfree.js"></script>'
            "<script>(async()=>{try{"
            f'const cf=await Cashfree({{mode:"{mode}"}});'
            f'await cf.checkout({{paymentSessionId:"{html.escape(session)}",'
            'redirectTarget:"_self"});'
            '}catch(e){document.getElementById("e").textContent='
            '"Couldn\'t open the payment page. Nothing has been charged — "+'
            '"ask the restaurant to send the bill again.";}})();</script>'
        ),
    )


@router.get("/{txnid}", response_class=HTMLResponse)
async def pay(txnid: str, db: AsyncSession = Depends(get_session)) -> HTMLResponse:
    """Open Cashfree's checkout for one unpaid order.

    ⚠️ **NO TOKEN ON THIS URL, AND THAT IS DELIBERATE — BUT IT IS WHY THE PAGE
    REVEALS ALMOST NOTHING.** The link goes to a diner over WhatsApp and has to
    survive being forwarded and re-opened, so it is the `dk…` id alone. Anyone
    holding it can therefore open a payment page for that order — which costs
    them money and tells them an amount and an order code, and nothing else. No
    address, no phone number, no items, and no way to change anything.
    """
    # ⚠️ **A `tk…` ID IS A TABLE'S WHOLE VISIT, NOT AN ORDER (README §205), AND
    # IT HAS TO BE CHECKED FIRST.** Falling through to the order lookup would
    # find nothing and tell a diner holding a perfectly good bill that we
    # cannot find their order.
    from app.dine_in.settle import is_settlement_txnid

    if is_settlement_txnid(txnid):
        return await _pay_table(txnid, db)

    order = await db.scalar(select(Order).where(Order.payment_txnid == txnid))
    if order is None:
        return _page("Not found", "<h1>We couldn't find that order</h1>"
                     "<p>The link may be out of date. Send a message on "
                     "WhatsApp and we'll sort it out.</p>")

    if order.status is not OrderStatus.pending_payment:
        # Paid, or cancelled. Either way there is nothing to collect, and
        # showing a payment button would take money for a second time.
        return _page("Already done", "<h1>This one's settled</h1>"
                     f"<p>Order {html.escape(order.code)} doesn't need paying "
                     "for. Check WhatsApp for the latest on it.</p>")

    from app.orders.sla import PAYMENT_WINDOW_MINUTES

    if datetime.now(UTC) >= as_utc(order.created_at) + timedelta(minutes=PAYMENT_WINDOW_MINUTES):
        return _page("Payment window closed", "<h1>The payment window has closed</h1>"
                     "<p>Start a fresh order on WhatsApp. If a payment reaches us "
                     "after cancellation, it will be refunded.</p>")

    try:
        body = await cashfree.get_order(txnid)
        session = str(body.get("payment_session_id") or "")
    except cashfree.CashfreeError:
        log.exception("could not read order %s for payment", txnid)
        session = ""

    if not session:
        return _page("Try again", "<h1>The payment page didn't open</h1>"
                     "<p>Nothing has been charged. Send <b>pay</b> on WhatsApp "
                     "and we'll send a fresh link.</p>")

    amount = html.escape(rupees(order.total_paise))
    code = html.escape(order.code)
    mode = "production" if settings.cashfree_mode == "production" else "sandbox"
    return _page(
        f"Pay {amount}",
        f"<h1>Order {code}</h1><p>Opening a secure payment page for "
        f"<b>{amount}</b>…</p><p id=e></p>",
        # ⚠️ THE SDK IS CASHFREE'S OWN AND THE SESSION NEVER TOUCHES OUR JS
        # BEYOND HANDING IT OVER. The card or UPI PIN is entered on their page,
        # which is the only reason this can be a plain HTML file at all.
        #
        # ⚠️ AND `mode` COMES FROM THE SERVER. A hardcoded "production" would
        # hand a sandbox session to the live gateway — the same trap
        # `frontend/lib/cashfree.ts` documents.
        script=(
            '<script src="https://sdk.cashfree.com/js/v3/cashfree.js"></script>'
            "<script>(async()=>{try{"
            f'const cf=await Cashfree({{mode:"{mode}"}});'
            f'await cf.checkout({{paymentSessionId:"{html.escape(session)}",'
            'redirectTarget:"_self"});'
            '}catch(e){document.getElementById("e").textContent='
            '"Couldn\'t open the payment page. Nothing has been charged — "+'
            '"send pay on WhatsApp for a fresh link.";}})();</script>'
        ),
    )
