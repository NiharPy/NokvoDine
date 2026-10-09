"""`/api/hours` — an owner changing when their kitchen takes orders (§206).

The thing this must never do is let the two descriptions of "open" disagree:
`opens_at`/`closes_at` are what `admission.is_open_at` ENFORCES, and
`restaurants.hours` is the sentence a diner is SHOWN. Before this route existed
only a NOKVO staff member could change either, and nothing kept them in step.
"""

from __future__ import annotations

from datetime import time

import pytest

from app.models import UserRole
from app.orders import admission

pytestmark = pytest.mark.asyncio


@pytest.fixture
async def owner(client, restaurant, make_user, sign_in):
    sign_in(
        client,
        await make_user("owner", role=UserRole.owner, restaurant=restaurant),
    )
    return restaurant


async def test_setting_the_times_rebuilds_the_diner_facing_sentence(
    client, owner
):
    """⚠️ **THE BUG THIS ROUTE WOULD OTHERWISE SHIP.** `render._hours` puts
    `restaurants.hours` in the greeting and nothing can read it back, so times
    changed without the sentence leave a kitchen advertising hours it no longer
    keeps — and the diner finds out by being refused."""
    answer = await client.patch(
        "/api/hours",
        json={"opens_at": "11:00", "closes_at": "23:00"},
    )

    assert answer.status_code == 200
    body = answer.json()
    assert body["opens_at"] == "11:00:00"
    assert body["closes_at"] == "23:00:00"
    # ⚠️ `_friendly`'S WORDING, so the greeting and the refusal agree: a diner
    # told "we open at 11am" must not read "11:00 – 23:00" on the greeting.
    assert body["hours"] == "11am – 11pm"


async def test_the_sentence_is_not_settable(client, owner):
    """A field for it would let a restaurant advertise hours it does not keep,
    which is the disagreement `sentence_for` exists to prevent."""
    answer = await client.patch(
        "/api/hours",
        json={
            "opens_at": "11:00",
            "closes_at": "23:00",
            "hours": "open whenever you like",
        },
    )

    assert answer.status_code == 200
    assert answer.json()["hours"] == "11am – 11pm"


async def test_one_time_alone_is_refused(client, owner):
    """⚠️ `is_open_at` TREATS ONE MISSING TIME AS ALWAYS OPEN, so a half-saved
    pair looks configured and behaves exactly as though it were not. The
    onboarding wizard refuses the same pair, and that refusal must not be the
    only one — this route is reachable without it."""
    answer = await client.patch(
        "/api/hours", json={"opens_at": "11:00"}
    )

    assert answer.status_code == 422


async def test_clearing_both_means_always_open(client, owner):
    """⚠️ NOT CLOSED. "Every restaurant row that exists today has NULLs here,
    and this feature must not retroactively close any of them"."""
    await client.patch(
        "/api/hours",
        json={"opens_at": "11:00", "closes_at": "23:00"},
    )

    answer = await client.patch(
        "/api/hours",
        json={"opens_at": None, "closes_at": None},
    )

    assert answer.status_code == 200
    body = answer.json()
    assert (body["opens_at"], body["closes_at"], body["hours"]) == (None, None, None)
    assert body["open_now"] is True


async def test_it_reports_whether_the_kitchen_is_open_right_now(
    client, owner
):
    """So staff see what a diner would, rather than working it out from two
    times and a clock. Asked of `admission`, which owns the overnight window."""
    now = admission.local_now("Asia/Kolkata").time()
    # A window that is open right now, whatever time the suite runs at: the
    # 24-hour case `is_open_at` recognises.
    await client.patch(
        "/api/hours",
        json={"opens_at": "09:00", "closes_at": "09:00"},
    )

    answer = await client.get("/api/hours")

    assert answer.json()["open_now"] is True
    assert answer.json()["hours"] == "24 hours", "and it says so in words"
    assert isinstance(now, time)


def test_an_overnight_window_reads_as_a_sentence_people_say():
    """18:00–02:00 is an ordinary kitchen, and the sentence has to survive it —
    `is_open_at` exists because the obvious comparison says it is never open."""
    assert admission.sentence_for(time(18, 30), time(2, 0)) == "6:30pm – 2am"
    assert admission.is_open_at(time(23, 0), time(18, 30), time(2, 0))
