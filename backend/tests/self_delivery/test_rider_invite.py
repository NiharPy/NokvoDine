"""Sending a new rider the Android app, once.

⚠️ THE INVITE IS A COLUMN AND A LOOP, NOT A LINE IN THE CREATE ENDPOINT. A
WhatsApp send inside the console's request has two failure modes and both are
bad: swallow the error and the invite is lost silently, or raise it and adding a
rider fails because Meta was briefly slow.
"""

from __future__ import annotations

import pytest
import pytest_asyncio
from sqlalchemy import select

from app.core.config import settings
from app.models.self_delivery import DeliveryPartner
from app.self_delivery.invite import RiderInviter


class Recorder:
    """A channel that remembers rather than sends."""

    def __init__(self, fail: bool = False) -> None:
        self.sent: list[dict] = []
        self.fail = fail

    async def send(self, payload: dict) -> str:
        if self.fail:
            raise RuntimeError("meta said no")
        self.sent.append(payload)
        return "wamid.test"


@pytest.fixture(autouse=True)
def _configured(monkeypatch):
    monkeypatch.setattr(settings, "platform_phone_number_id", "1288601484342062")
    monkeypatch.setattr(settings, "platform_access_token", "test-token")
    monkeypatch.setattr(settings, "rider_app_template", "nokvo_rider_app")
    monkeypatch.setattr(settings, "rider_app_template_language", "en")


async def test_a_new_rider_is_invited_once(db, sessions, restaurant, rider):
    channel = Recorder()
    inviter = RiderInviter(sessions, channel=channel)

    assert await inviter.drain_once() == 1
    assert len(channel.sent) == 1

    # ⚠️ AND NEVER AGAIN. The column is what stops a rider being messaged on
    # every tick for the rest of their employment.
    assert await inviter.drain_once() == 0
    assert len(channel.sent) == 1


async def test_it_names_the_rider_and_the_restaurant(
    db, sessions, restaurant, rider
):
    """The body parameters are positional and the template owns their order:
    rider first, restaurant second."""
    channel = Recorder()
    await RiderInviter(sessions, channel=channel).drain_once()

    body = channel.sent[0]["template"]["components"][0]["parameters"]
    assert body[0]["text"] == "Ravi"
    assert body[1]["text"] == restaurant.name
    # A static URL button takes no parameter; sending one is an error at Meta.
    assert len(channel.sent[0]["template"]["components"]) == 1


async def test_a_refused_send_is_retried_not_parked(db, sessions, restaurant, rider):
    """⚠️ THE COLUMN IS NOT STAMPED ON FAILURE. The realistic failures are a
    template still in review and a number typed wrong; stamping either would
    silently deny a working rider the app forever."""
    failing = RiderInviter(sessions, channel=Recorder(fail=True))
    assert await failing.drain_once() == 0

    fresh = (
        await db.execute(select(DeliveryPartner).where(DeliveryPartner.id == rider.id))
    ).scalar_one()
    assert fresh.app_invited_at is None

    working = Recorder()
    assert await RiderInviter(sessions, channel=working).drain_once() == 1


async def test_nothing_is_sent_without_a_template(
    db, sessions, restaurant, rider, monkeypatch
):
    """Unset is a supported state: riders keep the web page, which is what
    every rider had before the app existed."""
    monkeypatch.setattr(settings, "rider_app_template", "")
    channel = Recorder()

    assert await RiderInviter(sessions, channel=channel).drain_once() == 0
    assert channel.sent == []


async def test_an_inactive_rider_is_not_invited(db, sessions, restaurant, rider):
    rider.active = False
    await db.commit()

    channel = Recorder()
    assert await RiderInviter(sessions, channel=channel).drain_once() == 0
