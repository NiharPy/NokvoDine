"""Turning what a diner typed into a place on a map.

WHY THIS IS ITS OWN MODULE AND NEVER RAISES. Google is a dependency of a nicety,
not of ordering. An address this cannot resolve is still an address — it goes to
the kitchen exactly as the diner wrote it, which is what happened for every
order before this file existed. So every failure here returns an empty result:
no key configured, a timeout, a 429, a malformed body, Google being down. The
one thing that must never happen is a diner unable to order because a mapping
API had a bad afternoon.

PLACES API (NEW), NOT THE LEGACY AUTOCOMPLETE SERVICE, which is closed to new
customers — building on it now would be building on something already ending.

⚠️ THE SESSION TOKEN IS A BILLING MECHANISM, NOT A NICETY. Autocomplete calls
that share a session token, plus the one Details call that closes it, are billed
by Google as a SINGLE session. Mint it when a diner starts typing an address,
carry it to the Details call after they pick, then drop it. Omitting it bills
every call separately — a cost bug that no test will catch and no error will
report, because the results are identical either way.

BIASED, NOT RESTRICTED. `locationBias` pulls results towards the restaurant, so
a diner typing "MG Road" gets theirs rather than the one 600km away.
`locationRestriction` would be the stricter-sounding choice and is wrong: it
hides an address the diner genuinely means and leaves them with nothing to pick.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

import httpx

from app.core.config import settings

log = logging.getLogger("nokvo.chat.places")

AUTOCOMPLETE_URL = "https://places.googleapis.com/v1/places:autocomplete"
DETAILS_URL = "https://places.googleapis.com/v1/places/{place_id}"

#: Only what is actually stored. A field mask is priced as well as filtered —
#: asking for more than this costs more per call for data nothing reads.
DETAILS_FIELDS = "id,formattedAddress,location,addressComponents"

#: Every NOKVO restaurant is in India, the same assumption
#: `app/identity/phone.py` and `app/orders/admission.py` already make.
REGION = "in"

#: How far around the restaurant results are pulled towards, in metres. Wide
#: enough for a city, narrow enough to rank the local match first.
BIAS_RADIUS_M = 15000.0

#: A list message holds ten rows and one of them is "use what I typed", so a
#: handful of predictions is the practical ceiling anyway.
MAX_SUGGESTIONS = 5

#: Google is fast, and a diner is waiting for a WhatsApp reply. Past this the
#: verbatim address is better than a longer silence.
TIMEOUT_SECONDS = 5.0

#: Google's component types, mapped to our columns. Ordered: the first type that
#: matches wins, so `sublocality_level_1` beats the broader `sublocality`.
_AREA_TYPES = ("sublocality_level_1", "sublocality", "neighborhood", "route")
_CITY_TYPES = ("locality", "postal_town", "administrative_area_level_2")
_STATE_TYPES = ("administrative_area_level_1",)


@dataclass(frozen=True, slots=True)
class Suggestion:
    """One thing Google thinks the diner might have meant."""

    place_id: str
    title: str
    subtitle: str


@dataclass(frozen=True, slots=True)
class Resolved:
    """A place, with the coordinates that make a delivery radius checkable."""

    place_id: str
    formatted_address: str
    latitude: float
    longitude: float
    area: str | None = None
    city: str | None = None
    #: Google's `administrative_area_level_1`. Pidge's create-order refuses
    #: without it; see `app/delivery/pricing.py`.
    state: str | None = None
    pincode: str | None = None


def _component(components: list[dict], types: tuple[str, ...]) -> str | None:
    for wanted in types:
        for component in components:
            if wanted in (component.get("types") or []):
                text = component.get("longText") or component.get("shortText")
                if text:
                    return str(text)[:120]
    return None


class Places:
    """Google Places, or a well-behaved silence when it is not available."""

    def __init__(self, api_key: str | None = None, *, timeout: float | None = None):
        # ⚠️ AN EXPLICIT KEY IS FROZEN; THE DEFAULT IS NOT. `_key_override` is
        # only set when a caller passes one deliberately (`tests/cart/
        # test_places_client.py` does, to force configured/unconfigured on
        # purpose). Otherwise `_key` below reads `settings.google_places_api_key`
        # FRESH on every access — this class is built as a module-level
        # singleton (`app/api/places.py:_places`), so caching the setting at
        # construction would mean a value read before the key was ever set
        # (unset in every environment until it is configured) stays cached for
        # the life of the process, and `monkeypatch.setattr(settings, ...)` in
        # a test would silently do nothing. Demonstrated exactly that way:
        # `tests/api/test_places_proxy.py` passed locally, where a real key is
        # already in `.env` before the app imports, and failed in CI, where it
        # is not.
        self._key_override = api_key
        self._timeout = timeout if timeout is not None else TIMEOUT_SECONDS

    @property
    def _key(self) -> str:
        return (
            self._key_override
            if self._key_override is not None
            else settings.google_places_api_key
        )

    @property
    def configured(self) -> bool:
        """Whether there is a key to call with.

        An unconfigured deployment must behave EXACTLY like one where Google
        found nothing — the verbatim address, no coordinates, no radius check —
        rather than like one that is broken. That is what makes this feature
        safe to ship before the key exists.
        """
        return bool(self._key)

    async def suggest(
        self,
        query: str,
        *,
        latitude: float | None,
        longitude: float | None,
        session_token: str,
    ) -> list[Suggestion]:
        """What Google thinks this text means. `[]` for every failure.

        ⚠️ THE DINER PATH'S CONTRACT, UNCHANGED. A Places outage must degrade an
        address flow, never fail an order — see `_request`. Callers that NEED to
        tell "Google refused us" from "Google knows of no such place" use
        `suggest_or_none` below; this stays the lossy, safe one.
        """
        return await self.suggest_or_none(
            query,
            latitude=latitude,
            longitude=longitude,
            session_token=session_token,
        ) or []

    async def suggest_or_none(
        self,
        query: str,
        *,
        latitude: float | None,
        longitude: float | None,
        session_token: str,
    ) -> list[Suggestion] | None:
        """As `suggest`, but `None` means THE LOOKUP FAILED.

        ⚠️ `[]` AND `None` ARE DIFFERENT ANSWERS AND CONFLATING THEM COST REAL
        TIME. `[]` is Google saying "no such place"; `None` is Google refusing
        us — a key restricted to the wrong IP, the wrong API enabled, a quota,
        a timeout. `_request` collapses all of those to `None` on purpose so an
        order never fails over them, and the console then rendered the result
        the same way it renders no-matches: an empty dropdown, which draws
        nothing at all. A staff member typing a restaurant's address into what
        looked like a plain text box had no way to know Google had 403'd.

        The diner path keeps `suggest`. This exists for the console, where the
        person on the other side can actually act on the difference.
        """
        if not self.configured:
            return None
        if not query.strip():
            return []

        body: dict = {
            "input": query.strip(),
            "includedRegionCodes": [REGION],
            "sessionToken": session_token,
        }
        if latitude is not None and longitude is not None:
            body["locationBias"] = {
                "circle": {
                    "center": {"latitude": latitude, "longitude": longitude},
                    "radius": BIAS_RADIUS_M,
                }
            }

        payload = await self._post(AUTOCOMPLETE_URL, body)
        if payload is None:
            return None

        out: list[Suggestion] = []
        for row in (payload.get("suggestions") or [])[:MAX_SUGGESTIONS]:
            prediction = row.get("placePrediction") or {}
            place_id = prediction.get("placeId") or ""
            if not place_id:
                continue
            structured = prediction.get("structuredFormat") or {}
            title = (structured.get("mainText") or {}).get("text") or ""
            subtitle = (structured.get("secondaryText") or {}).get("text") or ""
            if not title:
                title = (prediction.get("text") or {}).get("text") or place_id
            out.append(
                Suggestion(
                    place_id=str(place_id),
                    title=str(title)[:120],
                    subtitle=str(subtitle)[:160],
                )
            )
        return out

    async def details(self, place_id: str, *, session_token: str) -> Resolved | None:
        """The chosen place, with coordinates. `None` for every failure."""
        if not self.configured or not place_id:
            return None

        payload = await self._get(
            DETAILS_URL.format(place_id=place_id),
            params={"sessionToken": session_token},
            fields=DETAILS_FIELDS,
        )
        if payload is None:
            return None

        location = payload.get("location") or {}
        latitude, longitude = location.get("latitude"), location.get("longitude")
        if latitude is None or longitude is None:
            # A place with no coordinates cannot do the one job this call
            # exists for. Treated as no answer rather than a partial one.
            log.info("places details for %s carried no location", place_id)
            return None

        components = payload.get("addressComponents") or []
        return Resolved(
            place_id=str(payload.get("id") or place_id),
            formatted_address=str(payload.get("formattedAddress") or "")[:300],
            latitude=float(latitude),
            longitude=float(longitude),
            area=_component(components, _AREA_TYPES),
            city=_component(components, _CITY_TYPES),
            state=_component(components, _STATE_TYPES),
            pincode=_component(components, ("postal_code",)),
        )

    # ------------------------------------------------------------- transport

    async def _post(self, url: str, body: dict) -> dict | None:
        return await self._call("POST", url, json=body)

    async def _get(self, url: str, *, params: dict, fields: str) -> dict | None:
        return await self._call("GET", url, params=params, fields=fields)

    async def _call(
        self,
        method: str,
        url: str,
        *,
        json: dict | None = None,
        params: dict | None = None,
        fields: str | None = None,
    ) -> dict | None:
        """One place where every Google failure becomes `None`.

        Deliberately not `raise_for_status()`. A 4xx here is usually a key
        problem — restricted to the wrong IP, wrong API enabled, quota — and
        every one of them should degrade this feature rather than fail an
        order. Logged loudly enough to notice, quietly enough not to page.
        """
        headers = {"X-Goog-Api-Key": self._key}
        if fields:
            headers["X-Goog-FieldMask"] = fields

        try:
            async with httpx.AsyncClient(timeout=self._timeout) as client:
                response = await client.request(
                    method, url, headers=headers, json=json, params=params
                )
        except httpx.HTTPError as exc:
            log.warning("places unreachable: %s", exc)
            return None

        if response.status_code != 200:
            log.warning(
                "places %s -> %s: %s",
                url.rsplit("/", 1)[-1],
                response.status_code,
                response.text[:200],
            )
            return None

        try:
            return response.json()
        except ValueError:
            log.warning("places returned non-JSON")
            return None
