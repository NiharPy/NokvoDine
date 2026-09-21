"""Turning a pin and a craving into kitchens, on NOKVO's own number.

`app/platform_bot/handler.py` is the front door; this is the only part of it
that thinks. It answers one question — *which kitchens near this diner are
worth naming right now* — and it answers it out of parts that already existed
for `/dine`:

    app/discovery/query.py    the sentence -> a `Craving`
    app/api/discovery.py      a `Craving` + coordinates -> kitchens
    app/discovery/market.py   coordinates alone -> kitchens
    app/taste/graph.py        the diner's own history -> what to prefer

⚠️ NOTHING HERE IS NEW RANKING. Every one of those modules documents a rule it
exists to protect — the radius rule, constraints filtering rather than scoring,
tier-on-facts-rotate-inside-the-tier — and a second ranking written here would
quietly become a competing answer to the same question. This module chooses
between two existing retrievals and reorders their output by the diner's own
stated likes. It does not invent a score.

THE STATELESS PROBLEM, AND HOW THE REPLY IDS SOLVE IT

The bot on this number writes nothing (README §65), and that was kept when the
recommender was added. It creates one genuine difficulty. A recommendation
needs two facts — where the diner is, and what they want — and WhatsApp
delivers them in two separate messages: text carries no location, and a
location pin carries no text. A bot that remembers neither has, at the moment
the pin lands, forgotten the craving that prompted it.

So the coordinates travel in the reply ids instead of in a table:

    nokvo:rec:12.97160:77.61690:biryani

Every row of the follow-up list carries the pin the diner just shared. Tapping
one is a complete request — coordinates and craving in eight bytes of id — and
the bot answers it without ever having stored where anybody is. The pin lives
exactly as long as the message it is printed on, which is the shortest life any
copy of somebody's location can have while still being useful twice.

⚠️ WHAT THIS COSTS, SAID PLAINLY. A craving the diner TYPES after sharing a pin
cannot be paired with it — that path re-asks for the pin, and on a phone that
reads as a nag. The list exists to make the tap the common path, not to hide
that the typed path is worse. Storing the pin for a few minutes would fix it
and would also be the first thing this number ever remembered about anyone.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

from sqlalchemy.ext.asyncio import AsyncSession

from app.api.discovery import find_places
from app.channels import payloads
from app.core.config import settings
from app.core.similarity import fold
from app.discovery.market import market
from app.discovery.query import Craving, parse
from app.platform_bot import copy
from app.taste import graph

log = logging.getLogger("nokvo.platform_bot.recommend")

#: The reply-id prefix that carries a pin. Namespaced under `nokvo:` with the
#: two buttons in `handler.py`, for the reason stated there: these ids travel
#: on NOKVO's number and the cart ids in `app/chat/render.py` travel on a
#: restaurant's, and one shared prefix would make that an accident.
REC = "nokvo:rec"

#: ⚠️ NOT A REAL RESTAURANT, AND DELIBERATELY NOT ONE THAT COULD BE.
#: `graph.profile_for` scopes an un-consented diner's edges to the calling
#: restaurant (its RULE 1). This surface has no calling restaurant, so it passes
#: an id no row can hold: a diner who has consented to cross-restaurant sharing
#: gets their whole profile, and one who has not matches zero edges and gets an
#: empty one. That is the correct answer to "what may the front door know about
#: you", reached without weakening the rule or adding a second code path to it.
PLATFORM_SCOPE = 0

#: ⚠️ EIGHT, AND THE ARGUMENT THIS REPLACES IS WORTH KEEPING VISIBLE. It was
#: five, because "five names is a screenful on a phone. Past that the diner is
#: reading a directory rather than a recommendation, and the sixth is never
#: tapped." That reasoning was never measured — there is no tap-through data on
#: this surface yet — and it was traded for reach on 2026-09-21: a front door
#: signing kitchens up in one city shows more of them than one curating a
#: shortlist. The cost is real and is the old comment's: names seven and eight
#: are below the fold, and if they are never tapped this should go back to five
#: rather than stay at eight out of habit.
#:
#: The message is plain text (4096-character ceiling), not an interactive body,
#: so eight picks at roughly 110 characters each is nowhere near a limit. The
#: constraint here is the diner's attention, not Meta's.
MAX_PICKS = 8

#: Coordinate precision in a reply id. Five decimals is about a metre — far
#: past what a delivery radius can act on, and short enough that the id stays
#: well inside Meta's 200-character limit with a craving beside it.
COORD_DP = 5


@dataclass(frozen=True, slots=True)
class Pick:
    """One kitchen, flattened out of whichever retrieval produced it.

    Two retrievals feed this module — `find_places` when there is a craving and
    `market` when there is only a pin — and they return different shapes. They
    are normalised here so there is ONE renderer: a diner cannot tell which
    query answered them, and neither should the code that writes the message.
    """

    name: str
    distance_km: float | None
    open_now: bool | None
    whatsapp_phone: str | None
    cuisine: str | None
    #: ⚠️ A SEEDED LISTING, AND IT MUST NEVER BE NAMED HERE.
    #: `app/models/restaurant.py` states the rule this obeys: "a demo listing
    #: presented to a diner as a real business is a restaurant that cannot fill
    #: the order", and calls it a correctness requirement rather than
    #: bookkeeping. Carried on the Pick rather than filtered inside each
    #: retrieval because neither `find_places` nor `market` filters it — they
    #: hand it to the caller, and on the web a seeded card is a populated page
    #: while here it is a `wa.me` link to a business that will not answer.
    is_demo: bool = False
    #: The dishes that matched the craving, when a craving is what found them.
    #: Empty from the pin-only path, which matched no dish in particular.
    matched: tuple[str, ...] = ()


def encode(lat: float, lng: float, term: str = "") -> str:
    """A pin and a craving, small enough to ride in a reply id."""
    return f"{REC}:{lat:.{COORD_DP}f}:{lng:.{COORD_DP}f}:{term}"


def decode(reply_id: str | None) -> tuple[float, float, str] | None:
    """Read back what `encode` wrote, or None if this is not one of ours.

    Never raises. A reply id is diner-supplied data by the time it comes back
    through the webhook — it arrives as whatever Meta echoes, and a malformed
    one must be indistinguishable from an unrecognised button, which the
    handler answers with the greeting.
    """
    if not reply_id or not reply_id.startswith(f"{REC}:"):
        return None
    parts = reply_id.split(":", 4)
    if len(parts) < 4:
        return None
    try:
        lat = float(parts[2])
        lng = float(parts[3])
    except ValueError:
        return None
    if not (-90.0 <= lat <= 90.0 and -180.0 <= lng <= 180.0):
        return None
    return lat, lng, (parts[4] if len(parts) > 4 else "")


def _wa_link(phone: str | None) -> str | None:
    """A kitchen's own WhatsApp, as a link the diner can tap.

    ⚠️ THE DINER SENDS THE FIRST MESSAGE, NOT US. `copy.discover_body` already
    promised that — "you'll land in their WhatsApp with the message ready. You
    send it yourself" — and it is not a nicety. A restaurant's 24-hour window
    opens on a message the DINER sent; one this bot sent on their behalf would
    not open it, and would be a message from NOKVO appearing in a conversation
    the diner thinks is theirs.
    """
    digits = "".join(ch for ch in (phone or "") if ch.isdigit())
    return f"https://wa.me/{digits}" if digits else None


def _within(distance_km: float | None) -> bool:
    """Inside the radius this surface is allowed to call a recommendation.

    An unknown distance is NOT inside it. A kitchen with no coordinates cannot
    be placed, and `app/core/geo.py` is explicit that None means "no distance
    is knowable" and must never be read as zero — which here would promote
    every ungeocoded kitchen in the country to the top of a local list.
    """
    return distance_km is not None and distance_km <= settings.platform_radius_km


async def _from_craving(
    db: AsyncSession, craving: Craving, lat: float, lng: float
) -> list[Pick]:
    """Kitchens that can actually cook the thing that was asked for."""
    places = await find_places(db, craving, lat, lng, limit=MAX_PICKS * 2)
    return [
        Pick(
            name=place.name,
            distance_km=place.distance_km,
            open_now=place.open_now,
            whatsapp_phone=place.whatsapp_phone,
            cuisine=place.cuisine,
            is_demo=place.is_demo,
            matched=tuple(dish.name for dish in place.dishes[:2]),
        )
        for place in places
    ]


async def _from_pin(db: AsyncSession, wa_id: str, lat: float, lng: float) -> list[Pick]:
    """Kitchens worth naming when the diner has asked for nothing in particular.

    ⚠️ ONLY THE RAILS `market` ITSELF CALLS RECOMMENDATIONS. `Rail
    .is_recommendation` is False for every browse band, and market.py's comment
    on it is unambiguous: a band labelled "a bit further" is browsing and must
    never be presented as a pick. This surface presents picks, so it takes the
    rails that say they are picks and nothing else.
    """
    page = await market(db, lat=lat, lng=lng, seed=wa_id)
    picks: list[Pick] = []
    seen: set[str] = set()
    for rail in page.rails:
        if not rail.is_recommendation:
            continue
        for listing in rail.listings:
            restaurant = listing.restaurant
            if restaurant.name in seen:
                continue
            seen.add(restaurant.name)
            picks.append(
                Pick(
                    name=restaurant.name,
                    distance_km=listing.distance_km,
                    open_now=listing.open_now,
                    whatsapp_phone=restaurant.whatsapp_phone,
                    cuisine=restaurant.cuisine,
                    is_demo=restaurant.is_demo,
                )
            )
    return picks


def _prefer(picks: list[Pick], likes: list) -> list[Pick]:
    """Reorder by what this diner has liked before. Never filters.

    ⚠️ A LIKE IS NOT A CONSTRAINT, and README §26 draws that line: a constraint
    FILTERS — a diner who said vegetarian is not shown a chicken dish ranked
    slightly lower — while a preference only reorders. Dropping a kitchen for
    failing to match a taste edge would silently hide the nearest open place
    from somebody who was simply in the mood for something else today.

    Stable, so kitchens that match equally well keep the order the retrieval
    gave them — which is where the fairness rotation in `market.py` lives. A
    re-sort that was not stable would quietly discard it.
    """
    if not likes:
        return picks
    wanted = {fold(node.label) for node in likes if node.label}
    wanted |= {fold(node.key) for node in likes if node.key}
    wanted.discard("")
    if not wanted:
        return picks

    def hits(pick: Pick) -> int:
        haystack = fold(
            " ".join(filter(None, (pick.name, pick.cuisine, *pick.matched)))
        )
        return sum(1 for term in wanted if term and term in haystack)

    return sorted(picks, key=lambda pick: -hits(pick))


async def _profile(db: AsyncSession, wa_id: str):
    """The diner's tastes, or an empty profile — never an exception.

    Personalisation is the first thing to give up when something is wrong with
    it. A diner who asked for biryani near them gets biryani near them whether
    or not the taste graph is reachable, which is the same bargain
    `app/chat/places.py` strikes with Google.
    """
    try:
        return await graph.profile_for(
            db, diner_wa_id=wa_id, restaurant_id=PLATFORM_SCOPE
        )
    except Exception as exc:  # noqa: BLE001 - personalisation is never fatal
        log.warning("taste profile unavailable for %s: %s", wa_id, exc)
        return None


async def picks_for(
    db: AsyncSession, *, wa_id: str, lat: float, lng: float, craving: Craving
) -> list[Pick]:
    """The kitchens to name, in the order to name them."""
    profile = await _profile(db, wa_id)

    # ⚠️ A DIET IS A CONSTRAINT AND IS APPLIED AS ONE. `TasteProfile.diet` is
    # the one taste signal that must filter rather than reorder — README §26's
    # example is literally the vegetarian one — so it is folded into the
    # craving BEFORE retrieval rather than applied to the results after.
    if profile is not None and profile.diet is not None and craving.veg is None:
        if fold(profile.diet.key) in {"veg", "vegetarian"}:
            craving = Craving(
                terms=craving.terms,
                veg=True,
                max_price_paise=craving.max_price_paise,
                spice=craving.spice,
            )

    picks = (
        await _from_craving(db, craving, lat, lng)
        if not craving.is_empty()
        else await _from_pin(db, wa_id, lat, lng)
    )

    # ⚠️ THE RADIUS IS APPLIED HERE AND NOT DELEGATED. `find_places` ranks by
    # distance but is not bound by this surface's radius, and `market` uses its
    # own. One filter, at the point the message is composed, is what makes the
    # sentence the diner reads ("within 5 km") true of every name under it.
    picks = [
        pick for pick in picks if _within(pick.distance_km) and not pick.is_demo
    ]

    if profile is not None:
        picks = _prefer(picks, profile.likes)
    return picks[:MAX_PICKS]


def render(picks: list[Pick], lat: float, lng: float, craving: Craving) -> list[dict]:
    """The picks as WhatsApp messages: the names, then a way to ask again.

    Two messages, and the second one is the stateless trick: every row carries
    this pin, so the next craving costs the diner a tap instead of another
    location share.
    """
    if not picks:
        return [payloads.text("", copy.nothing_nearby(settings.platform_radius_km))]

    lines = []
    for pick in picks:
        line = f"*{pick.name}*"
        if pick.distance_km is not None:
            line += f" · {pick.distance_km:g} km"
        if pick.open_now is False:
            line += " · closed now"
        if pick.matched:
            line += f"\n_{', '.join(pick.matched)}_"
        link = _wa_link(pick.whatsapp_phone)
        if link:
            line += f"\n{link}"
        lines.append(line)

    out = [
        payloads.text(
            "",
            copy.picks_body(
                " ".join(craving.terms), settings.platform_radius_km, lines
            ),
        )
    ]

    shortcuts = copy.SHORTCUTS
    rows = [
        {"id": encode(lat, lng, term), "title": title, "description": ""}
        for term, title in shortcuts
    ]
    out.append(
        payloads.list_(
            "",
            copy.HEADER,
            copy.SHORTCUT_BODY,
            copy.SHORTCUT_BUTTON,
            [{"title": copy.SHORTCUT_SECTION, "rows": rows}],
        )
    )
    return out


async def answer(
    db: AsyncSession, *, wa_id: str, lat: float, lng: float, text: str
) -> list[dict]:
    """One pin plus whatever was asked for, as messages ready to send."""
    craving = parse(text) if text else Craving()
    picks = await picks_for(db, wa_id=wa_id, lat=lat, lng=lng, craving=craving)
    return render(picks, lat, lng, craving)
