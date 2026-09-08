"""The message-type tracker: what gets counted, and what must not be.

⚠️ EVERY TEST HERE IS ABOUT A NUMBER ON A PAGE BEING WRONG RATHER THAN ABSENT,
which is the failure mode a tally has. A tracker that shows nothing gets fixed
the day it ships; one that shows 3× the real figure, or quietly drops the most
expensive category, is believed.
"""

from __future__ import annotations

import pytest
from sqlalchemy import func, select

from app.api import webhooks
from app.messaging import usage
from app.models.message_usage import MessageCategory, MessageUsage

pytestmark = pytest.mark.asyncio


def status(
    wamid: str = "wamid.OUT1",
    *,
    state: str = "sent",
    category: str | None = "utility",
    billable: bool = True,
    timestamp: str = "1788825600",  # 2026-09-08T00:00:00Z
    recipient: str = "919000000001",
) -> dict:
    body = {
        "id": wamid,
        "status": state,
        "timestamp": timestamp,
        "recipient_id": recipient,
    }
    if category is not None:
        body["pricing"] = {
            "billable": billable,
            "pricing_model": "PMP",
            "category": category,
            "type": "regular",
        }
    return body


def envelope(phone_number_id: str, *statuses: dict) -> dict:
    return {
        "object": "whatsapp_business_account",
        "entry": [
            {
                "id": "waba-1",
                "changes": [
                    {
                        "field": "messages",
                        "value": {
                            "messaging_product": "whatsapp",
                            "metadata": {"phone_number_id": phone_number_id},
                            "statuses": list(statuses),
                        },
                    }
                ],
            }
        ],
    }


async def _rows(db) -> list[MessageUsage]:
    return list(
        (await db.execute(select(MessageUsage).order_by(MessageUsage.id)))
        .scalars()
        .all()
    )


# ------------------------------------------------------------ what it records


async def test_it_records_metas_category_not_ours(db, restaurant, make_account):
    account = await make_account(restaurant)

    await usage.record(db, account.phone_number_id, status(category="marketing"))

    (row,) = await _rows(db)
    assert row.category is MessageCategory.marketing
    assert row.restaurant_id == restaurant.id
    assert row.billable is True
    assert row.pricing_model == "PMP"
    assert row.recipient_wa_id == "919000000001"


async def test_all_four_categories_land_in_their_own_bucket(
    db, restaurant, make_account
):
    """The taxonomy, end to end. Four names in, four members out."""
    account = await make_account(restaurant)

    for i, name in enumerate(
        ("service", "marketing", "utility", "authentication")
    ):
        await usage.record(
            db, account.phone_number_id, status(f"wamid.{i}", category=name)
        )

    assert {r.category for r in await _rows(db)} == {
        MessageCategory.service,
        MessageCategory.marketing,
        MessageCategory.utility,
        MessageCategory.authentication,
    }


async def test_international_authentication_is_still_authentication(
    db, restaurant, make_account
):
    """A rate card, not a fifth type. See `_AUTHENTICATION_ALIASES`."""
    account = await make_account(restaurant)

    await usage.record(
        db, account.phone_number_id, status(category="authentication_international")
    )

    (row,) = await _rows(db)
    assert row.category is MessageCategory.authentication


async def test_billable_is_recorded_separately_from_the_category(
    db, restaurant, make_account
):
    """⚠️ A FREE SERVICE MESSAGE IS STILL A SERVICE MESSAGE.

    Service conversations became free on 2025-11-01, so a tab that inferred
    "billable" from the category would report spend nobody was charged for.
    """
    account = await make_account(restaurant)

    await usage.record(
        db,
        account.phone_number_id,
        status(category="service", billable=False),
    )

    (row,) = await _rows(db)
    assert row.category is MessageCategory.service
    assert row.billable is False


async def test_a_status_with_no_pricing_is_unknown_rather_than_dropped(
    db, restaurant, make_account
):
    """⚠️ THE GAP HAS TO BE COUNTABLE. See `MessageCategory.unknown`."""
    account = await make_account(restaurant)

    await usage.record(db, account.phone_number_id, status(category=None))

    (row,) = await _rows(db)
    assert row.category is MessageCategory.unknown


async def test_an_unrecognised_category_does_not_raise(
    db, restaurant, make_account
):
    """Meta has added category names before, and this runs inside a webhook."""
    account = await make_account(restaurant)

    await usage.record(db, account.phone_number_id, status(category="something_new"))

    (row,) = await _rows(db)
    assert row.category is MessageCategory.unknown


async def test_metas_timestamp_decides_the_day_not_ours(
    db, restaurant, make_account
):
    """A webhook retried after midnight must not move a message to the next day."""
    account = await make_account(restaurant)

    await usage.record(db, account.phone_number_id, status(timestamp="1788825600"))

    (row,) = await _rows(db)
    assert row.occurred_at.replace(tzinfo=None).isoformat().startswith("2026-09-08")


async def test_a_message_from_the_platform_number_is_kept_with_a_null_tenant(db):
    """⚠️ NOKVO'S OWN SPEND IS THE LINE NOBODY ELSE WATCHES.

    Sign-in codes go out from a number that belongs to no restaurant. They are
    `authentication`, the priciest category, and dropping them would make the
    total look better than the invoice.
    """
    await usage.record(db, "pnid-platform", status(category="authentication"))

    (row,) = await _rows(db)
    assert row.restaurant_id is None
    assert row.category is MessageCategory.authentication


# --------------------------------------------------------- what it must not do


async def test_three_statuses_for_one_message_are_one_row(
    db, restaurant, make_account
):
    """⚠️ OTHERWISE EVERY NUMBER ON THE PAGE IS TRIPLED.

    `sent`, `delivered` and `read` all arrive for the same message and all
    carry the same pricing block.
    """
    account = await make_account(restaurant)

    for state in ("sent", "delivered", "read"):
        await usage.record(db, account.phone_number_id, status(state=state))

    rows = await _rows(db)
    assert len(rows) == 1
    assert rows[0].status == "read"


async def test_a_late_status_does_not_move_the_message_backwards(
    db, restaurant, make_account
):
    """Webhooks are not ordered: `read` can arrive before `delivered`."""
    account = await make_account(restaurant)

    await usage.record(db, account.phone_number_id, status(state="read"))
    await usage.record(db, account.phone_number_id, status(state="delivered"))

    (row,) = await _rows(db)
    assert row.status == "read"


async def test_a_later_status_without_pricing_does_not_erase_the_category(
    db, restaurant, make_account
):
    """⚠️ COUNTS WOULD DRAIN INTO `unknown` WITH NOTHING LOOKING WRONG."""
    account = await make_account(restaurant)

    await usage.record(db, account.phone_number_id, status(category="marketing"))
    await usage.record(
        db, account.phone_number_id, status(state="read", category=None)
    )

    (row,) = await _rows(db)
    assert row.category is MessageCategory.marketing


async def test_an_unknown_row_is_upgraded_when_the_category_finally_arrives(
    db, restaurant, make_account
):
    """The one direction the fill-in runs, because it is an improvement."""
    account = await make_account(restaurant)

    await usage.record(db, account.phone_number_id, status(category=None))
    await usage.record(
        db, account.phone_number_id, status(state="delivered", category="utility")
    )

    (row,) = await _rows(db)
    assert row.category is MessageCategory.utility
    assert row.billable is True


async def test_a_status_with_no_id_is_ignored(db):
    await usage.record(db, "pnid-1", {"status": "sent"})

    assert await db.scalar(select(func.count(MessageUsage.id))) == 0


# ------------------------------------------------------------- through the webhook


async def test_the_status_handler_records_through_the_envelope(
    db, sessions, restaurant, make_account, monkeypatch
):
    account = await make_account(restaurant)
    monkeypatch.setattr(webhooks, "SessionLocal", sessions)

    await webhooks.handle_statuses(
        envelope(
            account.phone_number_id,
            status("wamid.A", category="utility"),
            status("wamid.B", category="marketing"),
        )
    )

    assert {r.category for r in await _rows(db)} == {
        MessageCategory.utility,
        MessageCategory.marketing,
    }


async def test_a_sign_in_code_is_counted_before_the_login_branch_returns(
    db, sessions, restaurant, make_account, monkeypatch
):
    """⚠️ THE REGRESSION THIS ORDERING EXISTS TO PREVENT.

    `handle_statuses` `continue`s as soon as a status matches a login code, so
    a tally placed after that branch would miss every `authentication` message
    — the single most expensive category, and the one NOKVO itself pays for.
    """
    from datetime import UTC, datetime, timedelta

    from app.models.login_code import LoginCode

    account = await make_account(restaurant)
    db.add(
        LoginCode(
            phone="919000000009",
            code_hash="x" * 64,
            restaurant_id=restaurant.id,
            message_id="wamid.CODE",
            expires_at=datetime.now(UTC) + timedelta(minutes=10),
        )
    )
    await db.commit()
    monkeypatch.setattr(webhooks, "SessionLocal", sessions)

    await webhooks.handle_statuses(
        envelope(
            account.phone_number_id,
            status("wamid.CODE", state="delivered", category="authentication"),
        )
    )

    (row,) = await _rows(db)
    assert row.category is MessageCategory.authentication
