"""Reading Google's answers.

The shapes below are Places API (New) responses, copied from Meta's — sorry,
Google's — documented examples. Every field path in `app/chat/places.py` was
written by hand off that documentation, and a typo in one of them
(`placeId` vs `place_id`, `longText` vs `long_name`) produces no error at all:
it produces zero suggestions, which is a state this module treats as normal.
That is the trap these tests exist for. A parsing bug here is indistinguishable
from Google having nothing to say, and the fallback would quietly hide it
forever.

Transport is not exercised — `_call` is replaced. What is exercised is the part
that turns a JSON body into the fields the address book stores.
"""

from __future__ import annotations

import pytest

from app.chat.places import Places, Resolved, Suggestion

TOKEN = "session-abc"

AUTOCOMPLETE_BODY = {
    "suggestions": [
        {
            "placePrediction": {
                "place": "places/ChIJN1t_tDeuEmsRUsoyG83frY4",
                "placeId": "ChIJN1t_tDeuEmsRUsoyG83frY4",
                "text": {"text": "Sai Residency, Road Number 5, Banjara Hills"},
                "structuredFormat": {
                    "mainText": {"text": "Sai Residency"},
                    "secondaryText": {"text": "Road Number 5, Banjara Hills"},
                },
            }
        },
        {
            "placePrediction": {
                "placeId": "ChIJsecond",
                "text": {"text": "Sai Towers, Jubilee Hills"},
                "structuredFormat": {"mainText": {"text": "Sai Towers"}},
            }
        },
    ]
}

DETAILS_BODY = {
    "id": "ChIJN1t_tDeuEmsRUsoyG83frY4",
    "formattedAddress": "Sai Residency, Rd Number 5, Banjara Hills, Hyderabad, "
                        "Telangana 500034, India",
    "location": {"latitude": 17.4239, "longitude": 78.4738},
    "addressComponents": [
        {"longText": "Road Number 5", "types": ["route"]},
        {"longText": "Banjara Hills", "types": ["sublocality_level_1", "sublocality"]},
        {"longText": "Hyderabad", "types": ["locality"]},
        {"longText": "Telangana", "types": ["administrative_area_level_1"]},
        {"longText": "500034", "shortText": "500034", "types": ["postal_code"]},
    ],
}


def _places(monkeypatch, payload):
    places = Places(api_key="test-key")
    captured: dict = {}

    async def fake_call(method, url, *, json=None, params=None, fields=None):
        captured.update(
            {"method": method, "url": url, "json": json,
             "params": params, "fields": fields}
        )
        return payload

    monkeypatch.setattr(places, "_call", fake_call)
    return places, captured


# ------------------------------------------------------------- autocomplete


async def test_suggestions_are_read_out_of_the_documented_shape(monkeypatch):
    places, _ = _places(monkeypatch, AUTOCOMPLETE_BODY)

    found = await places.suggest(
        "sai residency", latitude=17.41, longitude=78.43, session_token=TOKEN
    )

    assert [s.place_id for s in found] == [
        "ChIJN1t_tDeuEmsRUsoyG83frY4",
        "ChIJsecond",
    ]
    assert found[0].title == "Sai Residency"
    assert found[0].subtitle == "Road Number 5, Banjara Hills"
    # A prediction with no secondary text is still usable, not skipped.
    assert found[1].title == "Sai Towers"
    assert found[1].subtitle == ""


async def test_the_request_carries_the_region_bias_and_session_token(monkeypatch):
    places, captured = _places(monkeypatch, AUTOCOMPLETE_BODY)

    await places.suggest("x", latitude=17.41, longitude=78.43, session_token=TOKEN)

    body = captured["json"]
    assert body["includedRegionCodes"] == ["in"]
    assert body["sessionToken"] == TOKEN
    # Bias, not restriction — a restriction hides an address the diner means.
    assert "locationBias" in body
    assert "locationRestriction" not in body
    assert body["locationBias"]["circle"]["center"] == {
        "latitude": 17.41,
        "longitude": 78.43,
    }


async def test_a_restaurant_with_no_coordinates_still_searches(monkeypatch):
    """Bias is an improvement, not a requirement."""
    places, captured = _places(monkeypatch, AUTOCOMPLETE_BODY)

    found = await places.suggest(
        "x", latitude=None, longitude=None, session_token=TOKEN
    )

    assert found
    assert "locationBias" not in captured["json"]


async def test_a_prediction_with_no_place_id_is_dropped(monkeypatch):
    places, _ = _places(monkeypatch, {"suggestions": [{"placePrediction": {}}]})

    assert await places.suggest(
        "x", latitude=None, longitude=None, session_token=TOKEN
    ) == []


@pytest.mark.parametrize("payload", [None, {}, {"suggestions": []}])
async def test_every_empty_answer_is_no_suggestions(monkeypatch, payload):
    """`None` is what `_call` returns for a timeout, a 4xx and a bad body."""
    places, _ = _places(monkeypatch, payload)

    assert await places.suggest(
        "x", latitude=None, longitude=None, session_token=TOKEN
    ) == []


async def test_an_unconfigured_client_never_calls_google(monkeypatch):
    places = Places(api_key="")

    async def explode(*a, **k):  # pragma: no cover - must not run
        raise AssertionError("called Google without a key")

    monkeypatch.setattr(places, "_call", explode)

    assert places.configured is False
    assert await places.suggest(
        "x", latitude=None, longitude=None, session_token=TOKEN
    ) == []
    assert await places.details("ChIJ", session_token=TOKEN) is None


async def test_blank_input_is_not_sent(monkeypatch):
    places, captured = _places(monkeypatch, AUTOCOMPLETE_BODY)

    assert await places.suggest(
        "   ", latitude=None, longitude=None, session_token=TOKEN
    ) == []
    assert captured == {}


# ------------------------------------------------------------------ details


async def test_details_are_read_out_of_the_documented_shape(monkeypatch):
    places, captured = _places(monkeypatch, DETAILS_BODY)

    resolved = await places.details("ChIJx", session_token=TOKEN)

    assert isinstance(resolved, Resolved)
    assert (resolved.latitude, resolved.longitude) == (17.4239, 78.4738)
    assert resolved.pincode == "500034"
    assert resolved.city == "Hyderabad"
    # `sublocality_level_1` wins over the broader `sublocality` and over `route`.
    assert resolved.area == "Banjara Hills"
    assert resolved.formatted_address.startswith("Sai Residency")
    assert captured["params"]["sessionToken"] == TOKEN
    # The field mask is priced as well as filtered.
    assert captured["fields"] == "id,formattedAddress,location,addressComponents"


async def test_a_place_with_no_coordinates_is_no_answer(monkeypatch):
    """The one job this call exists for. A partial answer is not a partial win —
    it would store an address that silently skips the radius check."""
    places, _ = _places(monkeypatch, {**DETAILS_BODY, "location": {}})

    assert await places.details("ChIJx", session_token=TOKEN) is None


async def test_missing_components_are_null_rather_than_guessed(monkeypatch):
    places, _ = _places(
        monkeypatch,
        {
            "id": "ChIJx",
            "formattedAddress": "Somewhere",
            "location": {"latitude": 1.0, "longitude": 2.0},
        },
    )

    resolved = await places.details("ChIJx", session_token=TOKEN)

    assert resolved is not None
    assert (resolved.area, resolved.city, resolved.pincode) == (None, None, None)


@pytest.mark.parametrize("payload", [None, {}])
async def test_a_failed_details_call_is_no_answer(monkeypatch, payload):
    places, _ = _places(monkeypatch, payload)

    assert await places.details("ChIJx", session_token=TOKEN) is None


def test_the_result_types_are_frozen():
    """Both are passed around and written onto a row; neither should be edited
    in flight by a caller that thought it had a copy."""
    with pytest.raises(Exception):
        Suggestion("a", "b", "c").place_id = "d"  # type: ignore[misc]
