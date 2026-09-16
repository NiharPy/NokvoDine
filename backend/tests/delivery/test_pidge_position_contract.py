"""Whether Pidge's order object carries a rider position — asked, not assumed.

⚠️ **ONE FACT BLOCKS DRAWING A COURIER'S RIDER ON OUR OWN MAP.** README §134
records everything else about it as decided: nothing stores a courier position,
Uber sends one we drop, and Pidge's measured endpoints do not include a location
call. What nobody knows is whether the ORDER response carries coordinates once a
real rider is moving — and that cannot be discovered the way the rest of this
provider's contract was, by sending an incomplete body and reading the
validation back. It only appears on a live delivery.

So this does not parse a position, store one, or render one. It reports whether
one is there, once per process, from the poll that already runs — and the answer
either unblocks the map or closes the question.

⚠️ THE PATHS, NEVER THE VALUES. A rider's live location is a named worker's
position, and the diner's address sits in the same payload.
"""

from __future__ import annotations

import logging

import pytest

from app.delivery import pidge


@pytest.fixture(autouse=True)
def unsaid(monkeypatch):
    """Each test gets a process that has not spoken yet."""
    monkeypatch.setattr(pidge, "_contract_noted", False)


WITH_POSITION = {
    "data": {
        "id": "PDG-1",
        "trips": [
            {
                "status": "out_for_delivery",
                "rider": {
                    "name": "Ramesh",
                    "mobile": "919812345678",
                    "location": {"latitude": 17.4239, "longitude": 78.4738},
                },
            }
        ],
    }
}

WITHOUT_POSITION = {
    "data": {"id": "PDG-1", "trips": [{"status": "picked_up", "rider": {"name": "R"}}]}
}


def test_it_finds_where_a_coordinate_lives(caplog):
    with caplog.at_level(logging.INFO, logger="nokvo.delivery.pidge"):
        pidge._note_position_contract(WITH_POSITION)

    assert "CARRIES" in caplog.text
    assert "data.trips[].rider.location.latitude" in caplog.text
    assert "data.trips[].rider.location.longitude" in caplog.text


def test_it_says_plainly_when_there_is_none(caplog):
    with caplog.at_level(logging.INFO, logger="nokvo.delivery.pidge"):
        pidge._note_position_contract(WITHOUT_POSITION)

    assert "NO coordinate-shaped keys" in caplog.text
    # And it says what follows from that, so the reader does not have to
    # reconstruct §134's reasoning from a bare negative.
    assert "tracking link" in caplog.text


def test_the_numbers_never_reach_the_log(caplog):
    """⚠️ A LIVE RIDER POSITION IS THE ONE THING THIS MUST NOT LEAK, and the
    diner's phone number is sitting in the same payload."""
    with caplog.at_level(logging.INFO, logger="nokvo.delivery.pidge"):
        pidge._note_position_contract(WITH_POSITION)

    assert "17.4239" not in caplog.text
    assert "78.4738" not in caplog.text
    assert "919812345678" not in caplog.text
    assert "Ramesh" not in caplog.text


def test_it_speaks_once_per_process(caplog):
    """The dispatcher re-checks every live delivery on a tick. The same line on
    each of them would bury the answer in the noise it made."""
    with caplog.at_level(logging.INFO, logger="nokvo.delivery.pidge"):
        for _ in range(5):
            pidge._note_position_contract(WITH_POSITION)

    assert caplog.text.count("CARRIES") == 1


def test_a_malformed_payload_cannot_fail_a_poll(caplog):
    """A diagnostic may never be the reason a delivery stops being tracked."""
    with caplog.at_level(logging.INFO, logger="nokvo.delivery.pidge"):
        pidge._note_position_contract({"data": "not a dict at all"})

    assert "NO coordinate-shaped keys" in caplog.text


@pytest.mark.parametrize(
    "payload, expected",
    [
        ({"lat": 1.0, "lng": 2.0}, {"lat", "lng"}),
        ({"a": {"b": {"longitude": "78.4"}}}, {"a.b.longitude"}),
        ({"trips": [{"latitude": 1}, {"latitude": 2}]}, {"trips[].latitude"}),
        ({"latitude": {"nested": 1}}, set()),
        ({"description": "latitude is mentioned here"}, set()),
    ],
)
def test_coordinate_paths(payload, expected):
    """⚠️ A KEY THAT HOLDS A DICT IS NOT A COORDINATE, and a string that merely
    mentions one is not either. Both would make this answer yes to a payload it
    cannot actually draw a rider from."""
    assert set(pidge._coordinate_paths(payload)) == expected


async def test_tracking_asks_the_question(monkeypatch, caplog):
    """The instrument runs where the answer will actually arrive: the poll the
    dispatcher already makes on every live delivery."""
    courier = pidge.Pidge({"username": "u", "password": "p"}, {})

    async def _request(method, path, **kwargs):
        return WITH_POSITION

    monkeypatch.setattr(courier, "_request", _request)

    with caplog.at_level(logging.INFO, logger="nokvo.delivery.pidge"):
        booking = await courier.track("PDG-1")

    assert booking is not None
    assert "CARRIES" in caplog.text
