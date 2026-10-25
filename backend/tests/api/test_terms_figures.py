"""The agreement states this restaurant's own price, and the record proves it.

§174 let a rep agree any monthly price between ₹2,500 and ₹7,500. v3 of the
agreement said *"All plans are ₹7,500 per month"* and named ₹90,000 as a
twelve-month commitment — **both false for every negotiated deal, in the one
document that is actually signed.**

v4 leaves three blanks and fills them per restaurant. That makes it the first
version that is a TEMPLATE rather than a page, and these pin the two
consequences:

  * the blanks must never reach a reader — `{{monthly}}` on a contract is a
    thing somebody can sign;
  * "they accepted v4" no longer identifies what they read, so the figures are
    recorded ON the acceptance. Without that, the signed document cannot be
    reproduced and the table stops answering the question it exists for.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from httpx import AsyncClient
from sqlalchemy import select

from app.api import terms as terms_api
from app.models.subscription import Subscription, SubscriptionStatus
from app.models.terms import CURRENT_VERSION, TermsAcceptance

pytestmark = pytest.mark.asyncio

AGREED = 250_000  # ₹2,500 — the floor, and nothing like the old fixed price


def _terms_dir() -> Path:
    return Path(terms_api.__file__).resolve().parent.parent / "legal" / "terms"


# ------------------------------------------------------------ the template


def test_v4_leaves_exactly_the_blanks_the_renderer_knows_about():
    """⚠️ A CLOSED SET. A blank nobody fills reaches an owner as braces, and
    `_fill` refuses to serve rather than let that happen — but only for the
    names it knows. This is what stops a fourth one being added silently."""
    import re

    text = (_terms_dir() / "v4.md").read_text(encoding="utf-8")
    found = set(re.findall(r"\{\{(\w+)\}\}", text))

    assert found == set(terms_api._PLACEHOLDERS)


def test_the_old_price_is_gone_from_v4_and_still_in_v3():
    """⚠️ THE REASON THIS IS A NEW VERSION AND NOT AN EDIT. Changing v3 would
    have rewritten what every past accepter agreed to."""
    assert "₹7,500 per month" not in (_terms_dir() / "v4.md").read_text("utf-8")
    assert "₹7,500 per month" in (_terms_dir() / "v3.md").read_text("utf-8")


def test_an_unknown_blank_refuses_to_render(monkeypatch):
    """⚠️ **FAIL CLOSED, AND THIS IS THE TEST THAT PROVES IT.** A 503 sends the
    owner to their rep. A rendered `{{whatever}}` gets signed."""
    from fastapi import HTTPException

    with pytest.raises(HTTPException) as refused:
        terms_api._fill("A charge of {{surprise}} per month.", None)

    assert refused.value.status_code == 503
    assert "could not be prepared" in str(refused.value.detail)


# ------------------------------------------------------- what each reader sees


async def _subscription(db, restaurant, *, paise=AGREED, months=12) -> Subscription:
    row = Subscription(
        restaurant_id=restaurant.id,
        plan_code="growth_12",
        term_months=months,
        monthly_paise=paise,
        status=SubscriptionStatus.pending_mandate,
    )
    db.add(row)
    await db.commit()
    await db.refresh(row)
    return row


async def test_the_owners_copy_states_their_own_price_and_term(
    db, restaurant, client: AsyncClient
):
    """The feature. ₹2,500 for 12 months, and the commitment that follows."""
    await _subscription(db, restaurant)
    token, _ = await terms_api.mint(db, restaurant, sent_by_user_id=None)
    await db.commit()

    body = (await client.get(f"/api/terms/{token}")).json()
    markdown = body["markdown"]

    assert body["version"] == CURRENT_VERSION
    assert "₹2,500 per month" in markdown
    assert "your term is 12 months" in markdown
    # ⚠️ 2,500 × 12, STATED. The commitment sentence is the one v3 got most
    # wrong for a negotiated deal — it named ₹90,000 to everybody.
    assert "₹30,000" in markdown
    assert "₹90,000" not in markdown
    assert "{{" not in markdown


async def test_a_one_month_term_reads_as_one_month(db, restaurant, client):
    """Plurals, in a contract. "your term is 1 months" is the kind of thing a
    lawyer stops reading at."""
    await _subscription(db, restaurant, paise=750_000, months=1)
    token, _ = await terms_api.mint(db, restaurant, sent_by_user_id=None)
    await db.commit()

    markdown = (await client.get(f"/api/terms/{token}")).json()["markdown"]

    assert "your term is 1 month." in markdown or "your term is 1 month*" in markdown
    assert "1 months" not in markdown


async def test_the_public_copy_names_no_figure(client: AsyncClient):
    """⚠️ **PUBLIC ON PURPOSE AND WITH NO RESTAURANT IN HAND.** The route exists
    so a contract is readable "before they are asked, and by their lawyer,
    without a token" — so the blanks are filled descriptively rather than left,
    and it is still the same template rather than a second document.

    ⚠️ **IT USED TO ASSERT "between ₹2,500 and ₹7,500 per month", AND §248 TOOK
    THAT OUT.** The instruction was to remove the monthly figure from every
    public surface, and this preview was the last one carrying it — `/terms` is
    linked from the footer of `/` and is not in `robots.ts`'s `DISALLOW`, so a
    crawler reaches it. The descriptive fill survives; only the description
    changed. What is asserted instead is the thing that was actually asked for,
    so a figure cannot come back here unnoticed.

    The SIGNED path is deliberately untested by this case and unchanged: with a
    subscription in hand the real numbers are still filled, which is what the
    cases above this one cover."""
    markdown = (await client.get("/api/terms")).json()["markdown"]

    assert "the amount agreed with you" in markdown
    assert "the term you choose" in markdown
    assert "{{" not in markdown

    # The regression this exists for. Not "no ₹ anywhere" — the diner-facing
    # platform fee is stated in figures elsewhere in the same document and
    # should be; it is the SUBSCRIPTION price that may not appear.
    assert "₹7,500" not in markdown
    assert "₹2,500" not in markdown


# --------------------------------------------- the record of what was signed


async def test_the_acceptance_records_the_figures_it_stated(
    db, restaurant, client: AsyncClient
):
    """⚠️ **THE ASSERTION THE WHOLE DESIGN RESTS ON.** The version names a
    template. Without these two columns the document somebody signed cannot be
    reproduced, and `terms_acceptances` stops answering what a dispute asks."""
    await _subscription(db, restaurant)
    token, _ = await terms_api.mint(db, restaurant, sent_by_user_id=None)
    await db.commit()

    response = await client.post(
        f"/api/terms/{token}/accept", json={"name": "Nihar P"}
    )
    assert response.status_code == 200

    row = (
        await db.execute(
            select(TermsAcceptance).where(
                TermsAcceptance.restaurant_id == restaurant.id
            )
        )
    ).scalar_one()
    await db.refresh(row)

    assert row.accepted_name == "Nihar P"
    assert row.monthly_paise == AGREED, "the price the document stated"
    assert row.term_months == 12


async def test_the_recorded_figure_does_not_follow_a_later_change(
    db, restaurant, client: AsyncClient
):
    """⚠️ **A SNAPSHOT, NOT A JOIN.** Reading the price off `subscriptions` at
    dispute time answers with whatever it says THEN. A signature is evidence
    about a moment — the same reason `orders.unit_price_paise` is a snapshot
    rather than a lookup against a menu that moves."""
    subscription = await _subscription(db, restaurant)
    token, _ = await terms_api.mint(db, restaurant, sent_by_user_id=None)
    await db.commit()
    await client.post(f"/api/terms/{token}/accept", json={"name": "Nihar P"})

    subscription.monthly_paise = 750_000
    await db.commit()

    row = (
        await db.execute(
            select(TermsAcceptance).where(
                TermsAcceptance.restaurant_id == restaurant.id
            )
        )
    ).scalar_one()
    await db.refresh(row)

    assert row.monthly_paise == AGREED, "what was on the page they signed"
