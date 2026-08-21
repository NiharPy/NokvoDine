"""The loop that decides WHICH restaurants are worth syncing.

Almost every test here is about not running. Meta allows 100 catalog batch
calls per hour per catalog, so a loop that visits every restaurant on every
tick is not merely wasteful — it stops working, and it stops working for the
busiest restaurant first.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from app.catalog import registry
from app.catalog.provider import CatalogError, CatalogUnavailable
from app.catalog.syncer import CatalogSyncer
from app.models.whatsapp import (
    ChannelProvider,
    ConnectionStatus,
    WhatsAppAccount,
)

CATALOG = "cat-1"


class FakeProvider:
    def __init__(self, raise_with: Exception | None = None) -> None:
        self.calls = 0
        self.raise_with = raise_with

    @property
    def configured(self) -> bool:
        return True

    async def apply(self, catalog_id, operations):
        self.calls += 1
        if self.raise_with:
            raise self.raise_with
        from app.catalog.provider import OperationResult

        return [OperationResult(op.retailer_id, True) for op in operations]

    async def list_retailer_ids(self, catalog_id):
        return set()


@pytest.fixture
def provider(monkeypatch):
    fake = FakeProvider()
    monkeypatch.setattr(registry, "provider_for", lambda account: fake)
    # `syncer` imported the symbol directly, so patch it there too.
    from app.catalog import syncer as syncer_module

    monkeypatch.setattr(syncer_module, "provider_for", lambda account: fake)
    return fake


@pytest.fixture
async def connected(db, restaurant):
    account = WhatsAppAccount(
        restaurant_id=restaurant.id,
        provider=ChannelProvider.meta_cloud,
        status=ConnectionStatus.live,
        phone_number_id="pnid-1",
        catalog_id=CATALOG,
    )
    db.add(account)
    await db.commit()
    await db.refresh(account)
    return account


async def test_a_first_sync_runs_even_though_nothing_changed(
    sessions, db, restaurant, make_item, connected, provider
):
    """A restaurant with no `catalog_products` rows has never been pushed, so
    "nothing has been updated since the last sync" must not skip it."""
    await make_item("chicken_biryani", "Chicken Biryani")

    assert await CatalogSyncer(sessions).drain_once() == 1
    assert provider.calls == 1


async def test_an_unchanged_menu_is_not_revisited(
    sessions, db, restaurant, make_item, connected, provider
):
    await make_item("chicken_biryani", "Chicken Biryani")
    syncer = CatalogSyncer(sessions, min_interval=timedelta(0))

    assert await syncer.drain_once() == 1
    assert await syncer.drain_once() == 0, "an unchanged menu was revisited"
    assert provider.calls == 1


async def test_an_edited_menu_is_revisited(
    sessions, db, restaurant, make_item, connected, provider
):
    item = await make_item("chicken_biryani", "Chicken Biryani")
    syncer = CatalogSyncer(sessions, min_interval=timedelta(0))
    await syncer.drain_once()

    item.price_paise = 35000
    item.updated_at = datetime.now(UTC) + timedelta(seconds=1)
    await db.commit()

    assert await syncer.drain_once() == 1
    assert provider.calls == 2


async def test_the_minimum_interval_holds_off_a_busy_console(
    sessions, db, restaurant, make_item, connected, provider
):
    """A restaurant edited ten times in a minute must not be pushed ten times.

    This is the guard that keeps the per-hour budget out of reach of console
    activity.
    """
    item = await make_item("chicken_biryani", "Chicken Biryani")
    syncer = CatalogSyncer(sessions, min_interval=timedelta(minutes=10))
    await syncer.drain_once()

    item.price_paise = 35000
    item.updated_at = datetime.now(UTC) + timedelta(seconds=1)
    await db.commit()

    assert await syncer.drain_once() == 0, "the minimum interval was ignored"


async def test_a_restaurant_without_a_catalog_is_never_a_candidate(
    sessions, db, restaurant, make_item, connected, provider
):
    await make_item("chicken_biryani", "Chicken Biryani")
    connected.catalog_id = None
    await db.commit()

    assert await CatalogSyncer(sessions).drain_once() == 0
    assert provider.calls == 0


@pytest.mark.parametrize(
    "status",
    [ConnectionStatus.pending, ConnectionStatus.awaiting_meta, ConnectionStatus.retired],
)
async def test_an_inactive_connection_is_never_a_candidate(
    sessions, db, restaurant, make_item, connected, provider, status
):
    await make_item("chicken_biryani", "Chicken Biryani")
    connected.status = status
    await db.commit()

    assert await CatalogSyncer(sessions).drain_once() == 0


async def test_an_unavailable_provider_is_not_a_failure(
    sessions, db, restaurant, make_item, connected, monkeypatch
):
    """Gupshup catalog management is unimplemented (Phase 0).

    That is structural, not transient — it must not be counted as a failure or
    logged at ERROR on every restaurant every minute.
    """
    from app.catalog import syncer as syncer_module

    fake = FakeProvider(raise_with=CatalogUnavailable("not implemented"))
    monkeypatch.setattr(syncer_module, "provider_for", lambda account: fake)
    await make_item("chicken_biryani", "Chicken Biryani")

    syncer = CatalogSyncer(sessions)
    assert await syncer.drain_once() == 0
    assert syncer.failed_count == 0


async def test_one_restaurant_failing_does_not_stop_the_tick(
    sessions, db, restaurant, make_item, connected, monkeypatch
):
    from app.catalog import syncer as syncer_module

    fake = FakeProvider(raise_with=CatalogError("429 rate limited"))
    monkeypatch.setattr(syncer_module, "provider_for", lambda account: fake)
    await make_item("chicken_biryani", "Chicken Biryani")

    syncer = CatalogSyncer(sessions)
    assert await syncer.drain_once() == 0
    assert syncer.failed_count == 1


async def test_the_loop_starts_and_stops_cleanly(sessions):
    syncer = CatalogSyncer(sessions, idle_seconds=0.01)
    await syncer.start()
    await syncer.stop()
    assert syncer.synced_count == 0
