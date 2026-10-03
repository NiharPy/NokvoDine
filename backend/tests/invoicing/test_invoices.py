"""Issuing a tax invoice, and refusing to issue one.

Two properties carry this whole area and neither is an ordinary unit test:

    AN ISSUED INVOICE NEVER CHANGES        it is a record, and a record that
                                           changes is not a record
    THE SERIES HAS NO GAPS                 Rule 46(b), and a gap is something
                                           somebody has to explain

Everything else here is in service of one of those, or of the third rule that
is easy to get wrong in the friendly direction: an unregistered supplier gets a
receipt, never a document that says "Tax Invoice" over a blank GSTIN.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from app.cart.service import CartService
from app.invoicing import service as invoicing
from app.invoicing.numbering import financial_year
from app.models import Invoice, OrderStatus
from app.orders.service import OrderService

from tests.cart.conftest import DINER

pytestmark = pytest.mark.asyncio

GSTIN = "36AAPFU0939F1ZW"  # Telangana (36), checksum valid.


@pytest.fixture
def orders(db):
    return OrderService(db)


@pytest.fixture
def carts(db):
    return CartService(db)


async def _register(db, restaurant, gstin: str = GSTIN):
    """Make this restaurant a registered supplier."""
    restaurant.gstin = gstin
    restaurant.legal_name = "Spice Route Foods LLP"
    restaurant.registered_address = "12 Road No 1, Banjara Hills, Hyderabad 500034"
    restaurant.state_code = gstin[:2]
    await db.commit()
    return restaurant


async def _completed(orders, carts, restaurant, menu, diner=DINER):
    """One order, taken all the way to completed — which is what issues.

    `other_menu` sells only the biryani, so the naan is added when it exists.
    Both menus clear the ₹200 minimum either way.
    """
    await carts.add_item(restaurant.id, diner, menu["chicken_biryani"].id, 1)
    if "butter_naan" in menu:
        await carts.add_item(restaurant.id, diner, menu["butter_naan"].id, 2)
    order = await orders.place_order(restaurant.id, diner)
    for status in (
        OrderStatus.preparing,
        OrderStatus.ready,
        OrderStatus.out_for_delivery,
        OrderStatus.completed,
    ):
        order = await orders.set_status(restaurant.id, order.code, status)
    return order


async def _invoice(db, order) -> Invoice | None:
    from sqlalchemy import select
    from sqlalchemy.orm import selectinload

    return await db.scalar(
        select(Invoice)
        .where(Invoice.order_id == order.id)
        .options(selectinload(Invoice.lines))
    )


# --------------------------------------------------------------- it is issued


async def test_completing_an_order_issues_the_invoice(
    db, orders, carts, restaurant, menu
):
    """⚠️ AT COMPLETION, WHICH IS THE TIME OF SUPPLY — not when somebody asks
    to download one, which would date the document wrongly."""
    await _register(db, restaurant)
    order = await _completed(orders, carts, restaurant, menu)

    invoice = await _invoice(db, order)

    assert invoice is not None
    assert invoice.number == 1
    assert invoice.financial_year == financial_year(order.completed_at)
    assert invoice.supplier_gstin == GSTIN
    assert invoice.supplier_legal_name == "Spice Route Foods LLP"
    assert {line.description.split(" · ")[0] for line in invoice.lines} == {
        "Chicken Biryani",
        "Butter Naan",
    }


async def test_the_document_adds_up_to_what_the_diner_paid(
    db, orders, carts, restaurant, menu
):
    """A tax invoice whose figures do not reconcile with the bill is worse than
    none — it invites the diner to distrust both."""
    await _register(db, restaurant)
    order = await _completed(orders, carts, restaurant, menu)

    invoice = await _invoice(db, order)

    assert invoice.taxable_paise == order.subtotal_paise
    assert invoice.cgst_paise + invoice.sgst_paise == order.tax_paise
    assert invoice.delivery_paise == order.delivery_paise
    assert invoice.service_paise == order.service_paise
    assert invoice.total_paise == order.total_paise
    assert (
        invoice.taxable_paise
        + invoice.cgst_paise
        + invoice.sgst_paise
        + invoice.delivery_paise
        + invoice.service_paise
        == invoice.total_paise
    )


async def test_nokvos_fee_is_not_the_restaurants_turnover(
    db, orders, carts, restaurant, menu
):
    """⚠️ THE LINE THAT MUST NOT MOVE. This document is issued in the
    RESTAURANT's name under the RESTAURANT's GSTIN, so `taxable_paise` is
    revenue they declare to the tax authority. The ₹7.50 is NOKVO AI LLP's
    income, collected alongside the food.

    Folding it in would overstate their turnover and put a third party's income
    inside their GST return — and it would be invisible, because the total
    would still add up.
    """
    from app.cart.service import DELIVERY_PLATFORM_FEE_PAISE

    await _register(db, restaurant)
    order = await _completed(orders, carts, restaurant, menu)

    invoice = await _invoice(db, order)

    assert invoice.service_paise == DELIVERY_PLATFORM_FEE_PAISE
    # The taxable value is the FOOD, and nothing else.
    assert invoice.taxable_paise == sum(l.line_paise for l in invoice.lines)
    assert DELIVERY_PLATFORM_FEE_PAISE not in (
        invoice.taxable_paise,
        invoice.taxable_paise - sum(l.line_paise for l in invoice.lines),
    ) or invoice.taxable_paise == sum(l.line_paise for l in invoice.lines)
    # And the GST charged is on the food, not on NOKVO's fee.
    assert invoice.cgst_paise + invoice.sgst_paise == order.tax_paise
    assert sum(line.line_paise for line in invoice.lines) == invoice.taxable_paise


async def test_the_tax_splits_into_cgst_and_sgst_with_nothing_lost(
    db, orders, carts, restaurant, menu
):
    """⚠️ AN ODD NUMBER OF PAISE CANNOT BE HALVED, and the stray paisa has to be
    placed rather than dropped or the document stops reconciling."""
    for tax in range(0, 40):
        split = invoicing.split_tax(tax)
        assert split.cgst_paise + split.sgst_paise == tax
        assert abs(split.cgst_paise - split.sgst_paise) <= 1


async def test_the_rate_is_recorded_so_it_never_has_to_be_divided_out(
    db, orders, carts, restaurant, menu
):
    await _register(db, restaurant)
    order = await _completed(orders, carts, restaurant, menu)

    assert (await _invoice(db, order)).tax_rate_percent == pytest.approx(5.0)


async def test_issuing_twice_returns_the_same_document(
    db, orders, carts, restaurant, menu
):
    """A second tax invoice for one supply is a duplicate, not a correction."""
    await _register(db, restaurant)
    order = await _completed(orders, carts, restaurant, menu)
    first = await _invoice(db, order)

    again = await invoicing.issue(db, order, restaurant)

    assert again.id == first.id


# ---------------------------------------------------------- it never changes


async def test_an_issued_invoice_survives_the_menu_changing_underneath_it(
    db, orders, carts, restaurant, menu
):
    """⚠️ THE REASON THE TABLE EXISTS AT ALL.

    Everything on this document could be derived from live rows, and deriving
    it would mean a dish renamed or re-priced silently rewrote a document
    already handed to a diner and possibly already filed with a return.
    """
    await _register(db, restaurant)
    order = await _completed(orders, carts, restaurant, menu)
    before = await _invoice(db, order)
    original = {
        "lines": [(l.description, l.unit_paise, l.line_paise) for l in before.lines],
        "total": before.total_paise,
        "taxable": before.taxable_paise,
    }

    menu["chicken_biryani"].name = "Royal Chicken Biryani"
    menu["chicken_biryani"].price_paise = 99900
    await db.commit()

    after = await _invoice(db, order)
    assert [
        (l.description, l.unit_paise, l.line_paise) for l in after.lines
    ] == original["lines"]
    assert after.total_paise == original["total"]
    assert after.taxable_paise == original["taxable"]


async def test_an_issued_invoice_survives_the_supplier_changing_its_details(
    db, orders, carts, restaurant, menu
):
    """A restaurant that later corrects its registered address must not
    retroactively alter what a filed document said."""
    await _register(db, restaurant)
    order = await _completed(orders, carts, restaurant, menu)
    before = await _invoice(db, order)

    restaurant.registered_address = "Somewhere else entirely"
    restaurant.legal_name = "A Different Name LLP"
    restaurant.tax_rate = 0.18
    await db.commit()

    after = await _invoice(db, order)
    assert after.supplier_address == before.supplier_address
    assert after.supplier_legal_name == "Spice Route Foods LLP"
    assert after.tax_rate_percent == pytest.approx(5.0)


# ------------------------------------------------------------- the series


async def test_the_series_is_consecutive_and_gapless(
    db, orders, carts, restaurant, menu
):
    await _register(db, restaurant)
    numbers = []
    for _ in range(5):
        order = await _completed(orders, carts, restaurant, menu)
        numbers.append((await _invoice(db, order)).number)

    assert numbers == [1, 2, 3, 4, 5]


async def test_each_supplier_has_its_own_series(
    db, orders, carts, restaurant, menu, other_restaurant, other_menu
):
    """⚠️ PER SUPPLIER, NOT PER PLATFORM. Rule 46(b) is a rule about one
    supplier's books, and a shared counter would make every restaurant's series
    full of gaps — which is the defect, not a cosmetic difference."""
    await _register(db, restaurant)
    await _register(db, other_restaurant, "27AAPFU0939F1ZV")

    mine = await _completed(orders, carts, restaurant, menu)
    theirs = await _completed(orders, carts, other_restaurant, other_menu)

    assert (await _invoice(db, mine)).number == 1
    assert (await _invoice(db, theirs)).number == 1


async def test_the_series_restarts_in_a_new_financial_year(
    db, orders, carts, restaurant, menu
):
    """⚠️ INDIA'S YEAR, NOT THE CALENDAR'S: 1 April to 31 March."""
    await _register(db, restaurant)
    first = await _completed(orders, carts, restaurant, menu)
    invoice = await _invoice(db, first)

    # Push the issued one into the previous year, then issue again.
    invoice.financial_year = "2020-21"
    await db.commit()

    second = await _completed(orders, carts, restaurant, menu)
    assert (await _invoice(db, second)).number == 1


def test_the_financial_year_boundary_is_the_first_of_april():
    def at(iso: str) -> str:
        return financial_year(datetime.fromisoformat(iso).replace(tzinfo=UTC))

    assert at("2026-03-31") == "2025-26"
    assert at("2026-04-01") == "2026-27"
    assert at("2027-03-31") == "2026-27"


# ------------------------------------------------- when there is no invoice


async def test_an_unregistered_supplier_issues_nothing(
    db, orders, carts, restaurant, menu
):
    """⚠️ NOT A LESSER INVOICE — NO INVOICE.

    A document saying "Tax Invoice" over a blank GSTIN is a false document, and
    the honest artefact is an order receipt. The order still completes.
    """
    order = await _completed(orders, carts, restaurant, menu)

    assert order.status is OrderStatus.completed
    assert await _invoice(db, order) is None


@pytest.mark.parametrize(
    "missing", ["gstin", "legal_name", "registered_address"]
)
async def test_a_partly_registered_supplier_issues_nothing(
    db, orders, carts, restaurant, menu, missing
):
    """All three, not just the GSTIN. An incomplete tax invoice is not a lesser
    document — it is one a recipient cannot rely on."""
    await _register(db, restaurant)
    setattr(restaurant, missing, None)
    await db.commit()

    order = await _completed(orders, carts, restaurant, menu)

    assert await _invoice(db, order) is None


async def test_a_failure_to_issue_never_un_completes_the_order(
    db, orders, carts, restaurant, menu, monkeypatch
):
    """⚠️ THE FOOD WAS DELIVERED. That is a fact about the world, and refusing
    to record it because a document could not be numbered would be the tail
    wagging the dog."""
    await _register(db, restaurant)

    async def boom(*_args, **_kwargs):
        raise RuntimeError("numbering exploded")

    monkeypatch.setattr("app.orders.service.invoicing.issue", boom)

    order = await _completed(orders, carts, restaurant, menu)

    assert order.status is OrderStatus.completed
    assert await _invoice(db, order) is None


async def test_only_a_completed_order_is_invoiced(
    db, orders, carts, restaurant, menu
):
    """An order still cooking has not been supplied, so there is nothing to
    invoice yet."""
    await _register(db, restaurant)
    await carts.add_item(restaurant.id, DINER, menu["chicken_biryani"].id, 1)
    await carts.add_item(restaurant.id, DINER, menu["butter_naan"].id, 2)
    order = await orders.place_order(restaurant.id, DINER)
    order = await orders.set_status(restaurant.id, order.code, OrderStatus.preparing)

    assert await _invoice(db, order) is None


def test_the_quoted_number_carries_its_year():
    """"2026-27/0007" — a number without its series identifies nothing."""
    invoice = Invoice(financial_year="2026-27", number=7)

    assert invoicing.document_number(invoice) == "2026-27/0007"
