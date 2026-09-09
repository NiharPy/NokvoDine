"""Remembering where a diner lives, and asking when we do not know.

The requirement in one sentence: **taken once, then remembered, unless they want
a different one.** That is three behaviours, and the third is the one that gets
forgotten — an address book with no way to add a second entry is a diner stuck
sending their order to the office because that is where they were on a Tuesday.

WHAT THIS PHASE DOES NOT DO. Nothing here calls Google. A typed address is kept
exactly as it was written, `latitude`/`longitude` stay null, and the distance
check that `RejectionReason.cannot_deliver` deserves is not yet possible. That
is deliberate sequencing rather than an oversight: the whole resolution step is
one module away (`app/chat/places.py`, not yet written), and every branch below
already treats "no coordinates" as an ordinary state rather than a failure — so
adding geocoding later fills columns in without moving any of this logic.

WHY VERBATIM AND NOT PARSED. It is tempting to pull a six-digit PIN code out of
the text with a regex, and it would be right most of the time. Most of the time
is the problem: a wrong PIN in a column that looks authoritative is worse than an
empty one, because the empty one makes somebody look at `raw`. This is the same
rule `app/menu/importer.py` applies to a price it cannot read — a null forces a
human to look, a guess does not.

DEDUPLICATION IS ON THE TEXT, casefolded and whitespace-collapsed. A diner who
types their address again rather than tapping the saved one should not end up
with two rows that differ by a capital letter, and they should certainly not see
both in the picker next time.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.chat.places import Places, Resolved, Suggestion
from app.core.geo import distance_km
from app.models.address import MAX_ADDRESS, DinerAddress

log = logging.getLogger("nokvo.chat.address")

#: Shortest thing accepted as an address. "yes", "ok" and "home" all arrive on
#: this path when a diner answers the prompt conversationally instead of with
#: an address, and storing them would poison the picker for every later order.
MIN_ADDRESS = 10

#: How many saved addresses a diner is offered. Five is already more places than
#: anyone orders food to, and the cap is what keeps the picker inside WhatsApp's
#: ten-row list budget with room for "somewhere else".
MAX_SAVED = 5


def _now() -> datetime:
    return datetime.now(UTC)


def normalise(raw: str | None) -> str:
    """The comparison form. Never stored — `raw` keeps the diner's own words."""
    return " ".join(str(raw or "").split()).casefold()


def looks_like_an_address(raw: str | None) -> bool:
    """Whether this is worth storing, or whether to ask again.

    Length alone, and only as a floor. Anything cleverer — requiring a digit,
    requiring a comma — refuses real addresses: plenty of Indian addresses are
    "Behind the Ganesh temple, Kondapur" with neither.
    """
    return len(" ".join(str(raw or "").split())) >= MIN_ADDRESS


#: The fields that make a `DinerAddress` mean what it means. Everything a
#: rider, a courier or an order snapshot reads is in here; ids, timestamps and
#: the soft-delete flag are not, because a rebuilt address is not the row.
_CARRIED = (
    "raw",
    "house_number",
    "floor",
    "landmark",
    "area",
    "city",
    "state",
    "pincode",
    "formatted_address",
    "google_place_id",
    "latitude",
    "longitude",
)


def to_json(address: DinerAddress) -> dict:
    """An address flattened enough to survive one round trip through a session.

    ⚠️ NOT `snapshot()`. That produces the shape `orders` stores — four keys,
    structured parts collapsed, built for a bill nobody edits afterwards. This
    one has to come BACK as a usable `DinerAddress`, so it keeps the fields
    apart.

    Needed because a diner who unticked "save this address" has an object with
    no row behind it (`id is None`, see `remember`), and an id is then not
    enough to find it again — which is exactly the case a fee confirmation
    would otherwise silently lose.
    """
    return {key: getattr(address, key, None) for key in _CARRIED}


def from_json(restaurant_id: int, diner_wa_id: str, data: dict) -> DinerAddress:
    """Rebuild a transient address. NEVER ADDED TO A SESSION.

    Tenancy comes from the caller, not from the stored blob: the restaurant and
    the diner are re-supplied rather than read back, so a tampered session value
    cannot point an order at another tenant.
    """
    return DinerAddress(
        restaurant_id=restaurant_id,
        diner_wa_id=diner_wa_id,
        raw=str((data or {}).get("raw") or "")[:MAX_ADDRESS],
        **{
            key: (data or {}).get(key)
            for key in _CARRIED
            if key != "raw"
        },
    )


class AddressBook:
    """One diner's addresses at one restaurant. Never crosses either boundary."""

    def __init__(self, db: AsyncSession) -> None:
        self._db = db

    async def saved(self, restaurant_id: int, diner_wa_id: str) -> list[DinerAddress]:
        """Most recently used first, deleted rows excluded, capped."""
        rows = (
            await self._db.execute(
                select(DinerAddress)
                .where(
                    DinerAddress.restaurant_id == restaurant_id,
                    DinerAddress.diner_wa_id == diner_wa_id,
                    DinerAddress.deleted_at.is_(None),
                )
                .order_by(DinerAddress.last_used_at.desc(), DinerAddress.id.desc())
                .limit(MAX_SAVED)
            )
        ).scalars().all()
        return list(rows)

    async def get(
        self, restaurant_id: int, diner_wa_id: str, address_id: int
    ) -> DinerAddress | None:
        """One address, or None.

        BOTH SCOPES IN THE WHERE CLAUSE, not just the id. The id arrives from a
        button the diner tapped, which means it arrives from outside — and a
        lookup by id alone would hand one diner another's address for the price
        of guessing an integer.
        """
        return (
            await self._db.execute(
                select(DinerAddress).where(
                    DinerAddress.id == address_id,
                    DinerAddress.restaurant_id == restaurant_id,
                    DinerAddress.diner_wa_id == diner_wa_id,
                    DinerAddress.deleted_at.is_(None),
                )
            )
        ).scalar_one_or_none()

    async def remember(
        self,
        restaurant_id: int,
        diner_wa_id: str,
        raw: str,
        *,
        house_number: str | None = None,
        landmark: str | None = None,
        persist: bool = True,
        resolved: Resolved | None = None,
    ) -> DinerAddress:
        """Store what the diner typed, or return the row that already says it.

        COMMITS, AND DOES SO INDEPENDENTLY OF THE ORDER. The first version of
        this held the address inside the order's transaction so that a refused
        order left no address behind, which sounds tidy and is wrong: a diner
        whose order was refused because the kitchen had closed still told us
        where they live. Making them type it again the next morning punishes
        them for the restaurant's opening hours.

        It also removes a trap. `OrderService.place_order` rolls back and
        retries on an order-code collision; an address flushed but uncommitted
        inside that transaction would vanish underneath the retry, leaving
        `diner_address_id` pointing at a row that no longer exists — for one
        order in 34,000, which is a bug nobody would ever reproduce.
        """
        cleaned = " ".join(str(raw or "").split())[:MAX_ADDRESS]
        wanted = normalise(cleaned)

        if persist:
            # ⚠️ THE SAME PLACE, HOWEVER IT WAS SPELLED. Dedup was `raw` alone,
            # so "Sai Residency Rd 5" and "sai residency, road no 5" became two
            # rows — two identical-looking choices in the picker, and the diner
            # picking the older one gets the flat number they later corrected.
            # `google_place_id` is Google's answer to "is this the same place",
            # and it is exactly the question being asked here.
            #
            # `raw` stays as the second test, because it is the only one that
            # works before a place is geocoded — which is every row on a
            # deployment with no Places key, per `Places.configured`.
            place_id = getattr(resolved, "place_id", None)
            for existing in await self.saved(restaurant_id, diner_wa_id):
                same_place = bool(place_id) and existing.google_place_id == place_id
                if not same_place and normalise(existing.raw) != wanted:
                    continue
                # The same street, a corrected flat number. Update rather than
                # duplicate: dedup is on `raw` because that is what the diner
                # recognises in the picker, and two rows differing only by
                # floor would be two identical-looking choices.
                existing.last_used_at = _now()
                if house_number:
                    existing.house_number = house_number
                if landmark:
                    existing.landmark = landmark
                if resolved is not None:
                    # An address stored before Google was wired up, now
                    # geocoded. Filling it in is what makes the radius check
                    # start working for a diner who has been ordering for
                    # months — without it they would keep the null coordinates
                    # they were first saved with, forever.
                    _apply(existing, resolved)
                await self._db.commit()
                return existing

        address = DinerAddress(
            restaurant_id=restaurant_id,
            diner_wa_id=diner_wa_id,
            raw=cleaned,
            house_number=house_number or None,
            landmark=landmark or None,
            last_used_at=_now(),
        )
        if resolved is not None:
            _apply(address, resolved)
        if not persist:
            # NOT ADDED TO THE SESSION. The diner unticked "save this address",
            # so it exists only long enough to be copied onto the order by
            # `DinerAddress.snapshot()` — which is a plain read of the object's
            # own fields and needs no row behind it. `diner_address_id` comes
            # out as None, which is exactly true: there is no address to point
            # at.
            return address

        self._db.add(address)
        await self._db.commit()
        await self._db.refresh(address)
        return address

    async def touch(self, address: DinerAddress) -> None:
        """Mark an address as the one most recently ordered to.

        What makes the picker put the right place first for a diner who
        alternates between home and the office. Committed here rather than left
        to the order's transaction for the same reason `remember` is.
        """
        if address.id is None:
            # A one-off address the diner asked us not to keep. There is no row
            # to bump, and committing a transient object would either do
            # nothing or — worse — persist the thing they declined.
            return
        address.last_used_at = _now()
        await self._db.commit()

    async def forget(
        self, restaurant_id: int, diner_wa_id: str, address_id: int
    ) -> bool:
        """Soft-delete. See the model docstring on why the row survives."""
        address = await self.get(restaurant_id, diner_wa_id, address_id)
        if address is None:
            return False
        address.deleted_at = _now()
        return True


def _apply(address: DinerAddress, resolved: Resolved) -> None:
    """Copy what Google knows onto the row, leaving `raw` alone.

    `raw` IS NEVER OVERWRITTEN. Google's `formattedAddress` is tidier and it is
    not what the diner will recognise in a picker six weeks from now, nor what
    matches the name on the gate. The two disagreeing is information; collapsing
    them loses it.
    """
    address.google_place_id = resolved.place_id
    address.formatted_address = resolved.formatted_address or None
    address.latitude = resolved.latitude
    address.longitude = resolved.longitude
    address.area = resolved.area
    address.city = resolved.city
    address.state = resolved.state
    address.pincode = resolved.pincode


class AddressResolver:
    """What a typed address might mean, according to a map.

    Thin on purpose. `Places` already turns every failure into an empty result,
    so this adds the one decision that is NOKVO's rather than Google's: an
    address nothing recognised is still an address, and the order goes through
    carrying exactly what the diner wrote.
    """

    def __init__(self, db, places: Places | None = None) -> None:
        self._db = db
        self._places = places or Places()
        self._book = AddressBook(db)

    @property
    def configured(self) -> bool:
        """Whether there is a Google key to call with. Exposed so a caller can
        tell "nobody has turned this on" apart from "Google found nothing" for
        its own logging/metrics — `suggest` deliberately can't, since both
        return the identical empty list."""
        return self._places.configured

    async def suggest(
        self, restaurant, typed: str, *, session_token: str
    ) -> list[Suggestion]:
        """Candidates for what the diner meant, biased towards the kitchen.

        An empty list means Google could not help — no key configured, Google
        down, or a lane it has never heard of. The caller no longer has a
        verbatim path to fall back to; every order must carry a geocoded
        address, so an empty list here sends the diner back to retype.
        """
        return await self._places.suggest(
            typed,
            latitude=restaurant.latitude,
            longitude=restaurant.longitude,
            session_token=session_token,
        )

    async def adopt(
        self,
        restaurant_id: int,
        diner_wa_id: str,
        place_id: str,
        *,
        typed: str,
        session_token: str,
        house_number: str | None = None,
        landmark: str | None = None,
        persist: bool = True,
    ) -> DinerAddress | None:
        """Resolve a chosen prediction and store it. `None` if Google will not.

        The Details call CLOSES the billing session opened by `suggest` — see
        the module docstring in `app/chat/places.py`. Passing the same token is
        the difference between one billed session and several.
        """
        resolved = await self._places.details(place_id, session_token=session_token)
        if resolved is None:
            return None

        return await self._book.remember(
            restaurant_id,
            diner_wa_id,
            # THE DINER'S OWN WORDS STAY THE ADDRESS. Google's line is stored
            # beside it, not over it.
            typed or resolved.formatted_address,
            house_number=house_number,
            landmark=landmark,
            persist=persist,
            resolved=resolved,
        )


# ------------------------------------------------------------ can we get there


def delivery_distance_km(restaurant, address) -> float | None:
    """Kilometres from kitchen to door, or None when that is not knowable."""
    return distance_km(
        getattr(restaurant, "latitude", None),
        getattr(restaurant, "longitude", None),
        getattr(address, "latitude", None),
        getattr(address, "longitude", None),
    )


def too_far(restaurant, address) -> float | None:
    """The distance, when it is outside the radius. `None` means deliver it.

    THREE WAYS TO ANSWER "DELIVER IT", and they are all the same answer on
    purpose: the restaurant set no radius, the restaurant has no coordinates, or
    the address has none. A missing input must never become a refusal — that
    would turn "we have not geocoded you yet" into "we do not deliver to you",
    which is the failure this check exists to prevent, arriving from the other
    direction.
    """
    radius = getattr(restaurant, "delivery_radius_km", None)
    if not radius or radius <= 0:
        return None

    distance = delivery_distance_km(restaurant, address)
    if distance is None:
        return None

    return distance if distance > radius else None
