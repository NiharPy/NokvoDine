"""How far apart two points are. One implementation, two callers.

MOVED HERE RATHER THAN COPIED. This was `app/api/discovery.py:_distance_km`,
answering "how far is this kitchen from me" for the diner's search. Delivery
needs the same number for the opposite question — "is this diner inside what the
kitchen will drive to" — and a second haversine written next to the first is two
functions that agree today and disagree after somebody tunes one of them.

The same instruction the menu-import plan gave for `_unique_slug`, applied.

WHY IT RETURNS `None` RATHER THAN RAISING. Coordinates are optional everywhere
they appear here: a restaurant may have no lat/lng, and an address a diner typed
has none until Google has seen it. `None` means "no distance is knowable", and
every caller must read it as "skip the check" — never as zero, which would place
an unknown address next door to the kitchen.
"""

from __future__ import annotations

from math import asin, cos, radians, sin, sqrt

#: Mean Earth radius, kilometres (IUGG). Named so the magic number in the
#: formula below is not one.
EARTH_RADIUS_KM = 6371.0088


def distance_km(
    lat1: float | None,
    lon1: float | None,
    lat2: float | None,
    lon2: float | None,
) -> float | None:
    """Great-circle distance in kilometres, or None if either point is unknown.

    Rounded to one decimal because every consumer either shows it to a person
    ("14.2 km away") or compares it to a radius a restaurant typed in whole
    kilometres. Metre precision would be false precision on both counts.
    """
    if lat1 is None or lon1 is None or lat2 is None or lon2 is None:
        return None

    p1, p2 = radians(lat1), radians(lat2)
    a = (
        sin((p2 - p1) / 2) ** 2
        + cos(p1) * cos(p2) * sin(radians(lon2 - lon1) / 2) ** 2
    )
    return round(2 * EARTH_RADIUS_KM * asin(sqrt(a)), 1)
