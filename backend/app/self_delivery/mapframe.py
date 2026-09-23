"""Which piece of the world the diner's map shows, and where a point lands on it.

WHY THIS EXISTS. The tracking page used to re-fetch a rendered PNG with the
rider's marker baked into it every fifteen seconds. That is one Google request
per poll, per open tab, and — because the image is the marker — the rider only
ever moved when a new image arrived, in a visible jump, after the whole picture
flickered through `<img>`'s loading state.

So the picture is split in two. This module picks a STABLE frame (a centre, a
zoom, a size), the API renders exactly that frame as a plain basemap with
nothing drawn on it, and the browser positions the markers on top with the same
projection implemented in `frontend/lib/track/mercator.ts`. The basemap then
changes only when the rider leaves the frame — minutes apart, and browser-cached
in between — while the marker moves continuously.

⚠️ SPLITTING THE PICTURE DOES NOT SPLIT THE PRIVACY RULE. The old rendering
gated the rider's marker on `tracking.position_of` so the "a position is only
served during the trip" rule lived in one place. It still does: a basemap with
no markers discloses nothing, and the coordinates the browser draws come from
the same `position_of` gate via the JSON. Nothing here decides whether a rider
may be shown — this module is asked only WHERE TO LOOK.

⚠️ AND THE FRAME IS VALIDATED RATHER THAN TRUSTED. The browser asks for the
frame it is currently holding so the image is byte-identical between polls, but
an endpoint that renders any centre anybody names is an open Google Static Maps
proxy billed to us. `accepts` below is the whole defence: a frame must be near
the order it is asked about, at a zoom and size a phone would actually use.
"""

from __future__ import annotations

from dataclasses import dataclass
from math import asinh, atan, degrees, floor, log2, pi, radians, sinh, tan

from app.core.geo import distance_km

#: Web Mercator's logical tile size. The rendered PNG is asked for at `scale=2`
#: so it is twice this many device pixels, but the PROJECTION is in logical
#: pixels either way — `scale` sharpens the picture, it does not reframe it.
TILE = 256

#: Mercator is undefined at the poles and Google clamps here. Nothing NOKVO
#: delivers is near either, but a clamp is cheaper than a domain error.
MAX_LAT = 85.05112878

#: Static Maps refuses anything larger on the free tier.
MAX_SIZE = 640
MIN_SIZE = 120

#: Street level at the tight end; a city at the loose end. Below `MIN_ZOOM` two
#: points are so far apart that something is wrong with the data rather than
#: with the framing.
MIN_ZOOM = 9
MAX_ZOOM = 17

#: Logical pixels kept clear of the edge, so a marker sitting on the boundary is
#: still fully drawn and still has its label above it.
PADDING = 56

#: How far a requested frame may be from the order before it is refused. Wide
#: enough that a rider genuinely circling a large city still gets a basemap,
#: narrow enough that the endpoint cannot be pointed at another continent.
MAX_OFFSET_KM = 60.0


@dataclass(frozen=True, slots=True)
class Frame:
    """A basemap: this centre, this zoom, this many logical pixels.

    Frozen and slotted because it is compared for equality on every stream tick
    — a frame that has not changed must not produce a new image URL, or the
    caching this whole module exists for is undone.
    """

    center_lat: float
    center_lng: float
    zoom: int
    width: int
    height: int

    @property
    def key(self) -> str:
        """A short, stable identity the browser can use as a cache key.

        Coordinates are already quantised by `frame_for`, so this is exact
        rather than lossy — two frames with the same key ARE the same frame.
        """
        return (
            f"{self.zoom}"
            f"@{self.center_lat:.5f},{self.center_lng:.5f}"
            f"@{self.width}x{self.height}"
        )


# ------------------------------------------------------------------ projection
#
# The two functions the browser also implements. If either changes, change both
# — a projection that disagrees with the picture it is drawing on puts the rider
# in the wrong street, which is worse than showing no map at all.


def project(lat: float, lng: float, zoom: int) -> tuple[float, float]:
    """Latitude/longitude to world pixels at `zoom`. Origin is the top left."""
    lat = max(-MAX_LAT, min(MAX_LAT, lat))
    world = TILE * (2**zoom)
    x = (lng + 180.0) / 360.0 * world
    # The Mercator y, written with `asinh(tan(φ))` rather than the log-tangent
    # form. Same number, and it does not lose precision near the equator, which
    # is where a good deal of India is.
    y = (1.0 - asinh(tan(radians(lat))) / pi) / 2.0 * world
    return x, y


def unproject(x: float, y: float, zoom: int) -> tuple[float, float]:
    """World pixels back to latitude/longitude. The inverse of `project`."""
    world = TILE * (2**zoom)
    lng = x / world * 360.0 - 180.0
    lat = degrees(atan(sinh(pi * (1.0 - 2.0 * y / world))))
    return lat, lng


# ----------------------------------------------------------------- the framing


def _zoom_that_fits(
    points: list[tuple[float, float]], width: int, height: int
) -> int:
    """The tightest zoom at which every point is inside the padded frame.

    Counts down from `MAX_ZOOM` rather than solving for the span directly
    because zoom is an integer: solving gives 14.7, and the honest answer is
    whichever of 14 or 15 actually fits.
    """
    if len(points) < 2:
        # One point says nothing about how far to zoom out, so this is a choice
        # rather than a calculation: close enough to read street names, wide
        # enough that the next block is on screen.
        return 15

    usable_w = max(1, width - 2 * PADDING)
    usable_h = max(1, height - 2 * PADDING)

    for zoom in range(MAX_ZOOM, MIN_ZOOM - 1, -1):
        xs, ys = zip(*(project(lat, lng, zoom) for lat, lng in points))
        if (max(xs) - min(xs)) <= usable_w and (max(ys) - min(ys)) <= usable_h:
            return zoom
    return MIN_ZOOM


def _quantise(
    lat: float, lng: float, zoom: int, width: int, height: int
) -> tuple[float, float]:
    """Snap a centre to a grid, so small movements do not mint a new basemap.

    ⚠️ THIS IS THE POINT OF THE WHOLE MODULE. An un-snapped centre follows the
    rider metre by metre: every ping is a different URL, every different URL is
    a Google request and an `<img>` that flashes while it loads. Snapped to a
    grid one-eighth of the frame across, a rider moving down a street crosses a
    boundary every few hundred metres instead of every few seconds — and in
    between, the browser re-renders from cache and only the marker moves.

    An eighth rather than a half because a coarser grid buys fewer refetches at
    the cost of the rider sitting further off-centre, and a rider parked near
    the edge of the picture is what the padding is already spending space on.
    """
    cell_x = max(1.0, (width - 2 * PADDING) / 8.0)
    cell_y = max(1.0, (height - 2 * PADDING) / 8.0)
    x, y = project(lat, lng, zoom)
    return unproject(
        (floor(x / cell_x) + 0.5) * cell_x,
        (floor(y / cell_y) + 0.5) * cell_y,
        zoom,
    )


def frame_for(
    points: list[tuple[float, float]], *, width: int, height: int
) -> Frame | None:
    """A basemap that holds every point given, or None when there are none.

    `points` is whatever the page has to draw — the door, the rider, the
    kitchen — in no particular order and with no particular meaning here. A
    frame does not know what a marker is.
    """
    usable = [
        (lat, lng)
        for lat, lng in points
        if lat is not None and lng is not None
    ]
    if not usable:
        return None

    width = max(MIN_SIZE, min(MAX_SIZE, width))
    height = max(MIN_SIZE, min(MAX_SIZE, height))
    zoom = _zoom_that_fits(usable, width, height)

    xs, ys = zip(*(project(lat, lng, zoom) for lat, lng in usable))
    lat, lng = unproject(
        (min(xs) + max(xs)) / 2.0, (min(ys) + max(ys)) / 2.0, zoom
    )
    lat, lng = _quantise(lat, lng, zoom, width, height)
    return Frame(round(lat, 5), round(lng, 5), zoom, width, height)


def accepts(
    frame: Frame, near: list[tuple[float | None, float | None]]
) -> bool:
    """Whether this frame may be rendered for an order anchored at `near`.

    ⚠️ THE ONLY THING STOPPING THE IMAGE ROUTE BEING A FREE MAP PROXY. The
    browser names the frame so the URL stays stable between polls, which means
    anyone holding a tracking token could otherwise name Tokyo and spend our
    Static Maps quota an image at a time. A frame must be within
    `MAX_OFFSET_KM` of something the order actually involves.

    An order with no coordinates anywhere anchors nothing and is refused — the
    caller has no map to draw in that case either.
    """
    if not (MIN_ZOOM <= frame.zoom <= MAX_ZOOM):
        return False
    if not (MIN_SIZE <= frame.width <= MAX_SIZE):
        return False
    if not (MIN_SIZE <= frame.height <= MAX_SIZE):
        return False
    if not (-MAX_LAT <= frame.center_lat <= MAX_LAT):
        return False
    if not (-180.0 <= frame.center_lng <= 180.0):
        return False

    for lat, lng in near:
        away = distance_km(frame.center_lat, frame.center_lng, lat, lng)
        if away is not None and away <= MAX_OFFSET_KM:
            return True
    return False


def parse(
    center: str | None, zoom: int | None, size: str | None
) -> Frame | None:
    """A frame from query parameters, or None if they are not one.

    Malformed is None rather than an exception: the caller falls back to the
    frame it would have chosen anyway, so a stale or hand-typed URL renders a
    sensible map instead of a 422 the diner cannot act on.
    """
    if not center or zoom is None or not size:
        return None
    try:
        lat_text, lng_text = center.split(",", 1)
        width_text, height_text = size.lower().split("x", 1)
        return Frame(
            float(lat_text),
            float(lng_text),
            int(zoom),
            int(width_text),
            int(height_text),
        )
    except (TypeError, ValueError):
        return None
