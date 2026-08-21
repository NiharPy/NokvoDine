"""Inbound tenant resolution.

The most important tests in this package. A wrong answer here does not produce
an error — it produces one restaurant's diner talking to another restaurant's
kitchen, which README §7 names as the failure that ends a Tech Provider
relationship.
"""

from __future__ import annotations

import pytest

from app.channels import routing
from app.models.whatsapp import ConnectionStatus



async def test_resolves_a_live_account(db, restaurant, make_account):
    await make_account(restaurant, phone_number_id="106540352242922")
    assert await routing.resolve_tenant(db, "106540352242922") == restaurant.id


async def test_unknown_number_resolves_to_none_not_a_default(
    db, restaurant, make_account
):
    """The whole design. No fallback tenant, ever.

    A single restaurant existing must not make it the answer to every number —
    that is precisely the shape of fallback that would route a stranger's
    message into a real kitchen.
    """
    await make_account(restaurant, phone_number_id="106540352242922")
    assert await routing.resolve_tenant(db, "999999999999") is None
    assert await routing.resolve_tenant(db, "") is None
    assert await routing.resolve_tenant(db, None) is None


async def test_two_tenants_do_not_cross(db, restaurant, other_restaurant, make_account):
    await make_account(restaurant, phone_number_id="111")
    await make_account(other_restaurant, phone_number_id="222")

    assert await routing.resolve_tenant(db, "111") == restaurant.id
    assert await routing.resolve_tenant(db, "222") == other_restaurant.id


@pytest.mark.parametrize(
    "status",
    [
        ConnectionStatus.pending,
        ConnectionStatus.link_sent,
        ConnectionStatus.awaiting_meta,
        ConnectionStatus.suspended,
        ConnectionStatus.retired,
    ],
)
async def test_inactive_accounts_do_not_resolve(db, restaurant, make_account, status):
    """A retired connection must stop receiving orders.

    Its row keeps the number — the history is worth having — so resolution has
    to filter on status rather than on the column being present. `pending` is
    the same case from the other end: there is no kitchen behind it yet.
    """
    await make_account(restaurant, phone_number_id="333", status=status)
    assert await routing.resolve_tenant(db, "333") is None


async def test_migrating_still_resolves(db, restaurant, make_account):
    """A tenant mid-cutover must keep taking orders.

    `migrating` is ACTIVE on purpose: the whole promise of the provider seam is
    that moving a restaurant does not interrupt its service.
    """
    await make_account(
        restaurant, phone_number_id="444", status=ConnectionStatus.migrating
    )
    assert await routing.resolve_tenant(db, "444") == restaurant.id


async def test_cache_is_invalidated_on_demand(db, restaurant, make_account):
    """A stale cache entry routes a live diner's message to the wrong place."""
    account = await make_account(restaurant, phone_number_id="555")
    assert await routing.resolve_tenant(db, "555") == restaurant.id

    account.status = ConnectionStatus.retired
    await db.commit()

    # Still cached — this is the documented 60s window, not a bug.
    assert await routing.resolve_tenant(db, "555") == restaurant.id

    routing.invalidate("555")
    assert await routing.resolve_tenant(db, "555") is None


# ------------------------------------------------------------ envelope walking


def _envelope(phone_number_id: str, *messages: dict, statuses: list | None = None):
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
                            "metadata": {
                                "display_phone_number": "919000000000",
                                "phone_number_id": phone_number_id,
                            },
                            "contacts": [
                                {"profile": {"name": "Nihar"}, "wa_id": "919000000001"}
                            ],
                            "messages": list(messages),
                            "statuses": statuses or [],
                        },
                    }
                ],
            }
        ],
    }


async def test_iter_messages_walks_a_meta_envelope():
    """Gupshup's v3 subscription delivers this exact shape, which is the point."""
    payload = _envelope(
        "106540352242922",
        {"id": "wamid.A", "from": "919000000001", "type": "text",
         "text": {"body": "two biryanis"}},
        {"id": "wamid.B", "from": "919000000002", "type": "text",
         "text": {"body": "menu"}},
    )
    walked = list(routing.iter_messages(payload))

    assert [m["id"] for _, _, m in walked] == ["wamid.A", "wamid.B"]
    assert {pnid for pnid, _, _ in walked} == {"106540352242922"}
    assert walked[0][1][0]["wa_id"] == "919000000001"


async def test_iter_statuses_walks_delivery_reports():
    payload = _envelope(
        "106540352242922",
        statuses=[{"id": "wamid.OUT", "status": "delivered",
                   "recipient_id": "919000000001"}],
    )
    walked = list(routing.iter_statuses(payload))
    assert walked == [("106540352242922", {
        "id": "wamid.OUT", "status": "delivered", "recipient_id": "919000000001"
    })]


async def test_walkers_tolerate_an_empty_or_odd_envelope():
    """Meta sends non-message events too; they must not raise on the ack path."""
    assert list(routing.iter_messages({})) == []
    assert list(routing.iter_messages({"entry": [{"changes": [{"value": {}}]}]})) == []
    assert list(routing.iter_statuses({"entry": []})) == []
