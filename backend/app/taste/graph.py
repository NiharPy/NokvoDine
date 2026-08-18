"""Reading and writing the taste graph.

Two responsibilities: fold a signal into `diner_taste_edges` (write), and turn
those edges into a `TasteProfile` the composer can ground on (read).

THREE RULES THAT ARE NOT NEGOTIABLE, and where each is enforced:

1. **Consent is a WHERE clause, not a policy.** `profile_for()` filters edges to
   `source_restaurant_id = <calling restaurant>` unless the diner has consented
   to cross-restaurant sharing. Without consent the query *cannot* return
   another tenant's evidence — there is no code path that forgets to check.

2. **Allergens only ever suppress.** They come out in `suppressed_allergens`,
   which filters the shortlist, and they are stripped from `likes` and `avoids`
   so no renderer can put them in front of a diner. A wrong "likes spicy" costs
   a bad suggestion; a wrong claim about an allergy costs a hospital visit, and
   those two errors must not share a mechanism.

3. **Contradiction suppresses rather than resolves.** Vegetarian asserted at one
   restaurant, chicken ordered at another: the node is dropped entirely. Picking
   the heavier side would state something confident and possibly false about a
   person's diet or religious observance. Silence is the correct output.

Decay is applied at READ time from `last_observed_at`, so there is no batch job
and no stored score that goes stale between runs. Refreshing on new evidence is
also the right semantic: a taste re-confirmed last week is current regardless of
when it was first seen.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.diner import Diner
from app.models.menu import MenuItem
from app.models.taste import (
    DinerTasteEdge,
    MenuItemTasteEdge,
    NodeType,
    Polarity,
)
from app.taste.vocabulary import VOCABULARY

log = logging.getLogger("nokvo.taste.graph")

# What each kind of evidence is worth, and which way it points.
#
# An order outranks a statement on purpose: what someone actually paid for is
# stronger evidence than what they said they liked. A cart add is worth little
# because carts are edited constantly, and a removal is real but weak — people
# remove things for price and portion as often as for taste.
SOURCE_WEIGHTS: dict[str, tuple[Polarity, float]] = {
    "signal.order_placed": (Polarity.likes, 1.0),
    "signal.stated_preference": (Polarity.likes, 0.8),
    "signal.stated_aversion": (Polarity.avoids, 0.8),
    "signal.cart_added": (Polarity.likes, 0.3),
    "signal.cart_removed": (Polarity.avoids, 0.3),
}

# Preferences fade. 90 days halves a taste's weight, so a year-old habit still
# registers faintly and a month-old one is nearly intact.
HALF_LIFE_DAYS = 90.0

# Surfacing floors. Both must clear.
MIN_SCORE = 0.35
# One mention is not a preference — the same run-to-run variance measured on the
# classifier (19% of labels change between identical runs) applies to whatever
# reads a diner's message, so a single observation is not worth a durable belief.
MIN_EVIDENCE = 2
# ...except something the diner explicitly SAID. "I'm vegetarian" is not an
# inference from behaviour and does not need corroborating.
MIN_EVIDENCE_STATED = 1

# Below this a node is treated as absent for contradiction purposes, so a single
# stray signal cannot silence a well-evidenced preference.
CONTRADICTION_FLOOR = 0.15

# How many dishes to put in front of the model. Three: enough to feel personal,
# few enough that the reply stays a WhatsApp message.
SHORTLIST_SIZE = 3


@dataclass(frozen=True, slots=True)
class ScoredNode:
    key: str
    label: str
    node_type: NodeType
    score: float
    evidence_count: int
    # True if any contributing edge came from a restaurant other than the one
    # asking. Drives the wording only — never exposes WHICH restaurant.
    cross_restaurant: bool


@dataclass
class TasteProfile:
    """What may be shown, and what may only be used to filter."""

    likes: list[ScoredNode] = field(default_factory=list)
    avoids: list[ScoredNode] = field(default_factory=list)
    diet: ScoredNode | None = None
    spice: ScoredNode | None = None
    # Allergen keys. NEVER rendered — see rule 2. Only removes candidates.
    suppressed_allergens: frozenset[str] = frozenset()
    # (menu_item_id, name) from the CALLING restaurant's menu only.
    shortlist: list[tuple[int, str]] = field(default_factory=list)
    cross_restaurant: bool = False
    # Nodes dropped for contradicting themselves. Kept for observability; a
    # rising number here means the extractor is producing noise.
    suppressed_conflicts: tuple[str, ...] = ()

    def is_empty(self) -> bool:
        return not (self.likes or self.avoids or self.diet or self.spice)


def _aware(value: datetime) -> datetime:
    """Force UTC-aware.

    SQLite has no timezone type, so a `DateTime(timezone=True)` column written
    as aware reads back naive, and comparing the two raises. Postgres does not
    have this problem, which is exactly why it has to be handled here rather
    than discovered later — the offline suite is where these paths are actually
    exercised.
    """
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value


def _decayed(weight: float, last_seen: datetime) -> float:
    age_days = max(
        (datetime.now(UTC) - _aware(last_seen)).total_seconds() / 86400.0, 0.0
    )
    return weight * (0.5 ** (age_days / HALF_LIFE_DAYS))


async def get_or_create_diner(db: AsyncSession, wa_id: str) -> Diner:
    """The global diner row. Created lazily on first contact.

    Creating it costs nothing and carries no consent — a `Diner` with both
    consent columns NULL shares nothing, which is why `shares_across_restaurants`
    defaults to False rather than to "no row means no opinion".
    """
    found = (
        await db.execute(select(Diner).where(Diner.wa_id == wa_id))
    ).scalar_one_or_none()
    if found is not None:
        return found
    row = Diner(wa_id=wa_id)
    db.add(row)
    await db.flush()
    return row


async def record(
    db: AsyncSession,
    *,
    diner_id: int,
    node_key: str,
    polarity: Polarity,
    weight: float,
    restaurant_id: int | None,
    stated: bool = False,
    observed_at: datetime | None = None,
) -> None:
    """Fold one piece of evidence into the graph.

    Upserts on (diner, node, polarity, source restaurant) — the provenance is
    part of the identity, so evidence from two restaurants accumulates as two
    rows rather than being collapsed into one that could not be un-mixed later.

    Silently ignores a key outside the vocabulary. That is the last line of the
    same defence `vocabulary.resolve()` provides: callers are expected to have
    resolved already, and if one has not, an unknown concept still cannot become
    an edge.
    """
    if node_key not in VOCABULARY:
        log.debug("ignoring out-of-vocabulary node %r", node_key)
        return

    when = _aware(observed_at or datetime.now(UTC))
    edge = (
        await db.execute(
            select(DinerTasteEdge).where(
                DinerTasteEdge.diner_id == diner_id,
                DinerTasteEdge.node_key == node_key,
                DinerTasteEdge.polarity == polarity,
                DinerTasteEdge.source_restaurant_id == restaurant_id,
            )
        )
    ).scalar_one_or_none()

    if edge is None:
        db.add(
            DinerTasteEdge(
                diner_id=diner_id,
                node_key=node_key,
                polarity=polarity,
                source_restaurant_id=restaurant_id,
                weight=weight,
                evidence_count=1,
                stated=stated,
                first_observed_at=when,
                last_observed_at=when,
            )
        )
        # Flush, because `SessionLocal` is built with autoflush=False and the
        # SELECT above would not see a pending insert. Without this, projecting
        # an order that expresses the same node twice — which every order does,
        # since dishes share concepts — inserts a duplicate and the unique
        # constraint refuses the whole transaction.
        await db.flush()
        return

    edge.weight += weight
    edge.evidence_count += 1
    # Once stated, always stated: a diner who said "I'm vegetarian" does not
    # become an inference because they later ordered something consistent.
    edge.stated = edge.stated or stated
    if when > _aware(edge.last_observed_at):
        edge.last_observed_at = when


async def profile_for(
    db: AsyncSession,
    *,
    diner_wa_id: str,
    restaurant_id: int,
) -> TasteProfile:
    """The diner's tastes as this restaurant is allowed to see them.

    Returns an empty profile — not None, not an error — when there is no diner,
    no consent, or nothing above threshold. The caller renders nothing and the
    conversation takes exactly the path it takes today.
    """
    diner = (
        await db.execute(select(Diner).where(Diner.wa_id == diner_wa_id))
    ).scalar_one_or_none()
    if diner is None:
        return TasteProfile()

    consented = diner.shares_across_restaurants

    # RULE 1, enforced here and nowhere else. Without consent the query is
    # scoped to the calling restaurant, so cross-tenant evidence is not
    # withheld by a later check — it is never fetched.
    conditions = [DinerTasteEdge.diner_id == diner.id]
    if not consented:
        conditions.append(DinerTasteEdge.source_restaurant_id == restaurant_id)

    edges = (
        (await db.execute(select(DinerTasteEdge).where(*conditions))).scalars().all()
    )
    if not edges:
        return TasteProfile()

    # Aggregate across source restaurants into one score per (node, polarity).
    scores: dict[tuple[str, Polarity], float] = {}
    counts: dict[tuple[str, Polarity], int] = {}
    stated: dict[tuple[str, Polarity], bool] = {}
    foreign: dict[tuple[str, Polarity], bool] = {}
    for edge in edges:
        key = (edge.node_key, edge.polarity)
        scores[key] = scores.get(key, 0.0) + _decayed(edge.weight, edge.last_observed_at)
        counts[key] = counts.get(key, 0) + edge.evidence_count
        stated[key] = stated.get(key, False) or edge.stated
        if edge.source_restaurant_id != restaurant_id:
            foreign[key] = True

    # RULE 3. A node with meaningful evidence both ways says nothing usable.
    conflicts = {
        node
        for (node, _p) in scores
        if scores.get((node, Polarity.likes), 0.0) > CONTRADICTION_FLOOR
        and scores.get((node, Polarity.avoids), 0.0) > CONTRADICTION_FLOOR
    }
    # Diet is mutually exclusive across nodes, not just within one: "veg" liked
    # AND "non-veg" liked is the same contradiction wearing two labels, and it
    # is the one most likely to arise from a shared family phone.
    if (
        scores.get(("veg", Polarity.likes), 0.0) > CONTRADICTION_FLOOR
        and scores.get(("non-veg", Polarity.likes), 0.0) > CONTRADICTION_FLOOR
    ):
        conflicts |= {"veg", "non-veg"}

    profile = TasteProfile(
        cross_restaurant=any(foreign.values()),
        suppressed_conflicts=tuple(sorted(conflicts)),
    )

    allergens: set[str] = set()
    surfaced: list[ScoredNode] = []
    for (node_key, polarity), score in scores.items():
        if node_key in conflicts or node_key not in VOCABULARY:
            continue
        vocab = VOCABULARY[node_key]
        floor = MIN_EVIDENCE_STATED if stated[(node_key, polarity)] else MIN_EVIDENCE

        # RULE 2. An allergen is collected for suppression and then dropped, so
        # it cannot reach `likes`, `avoids`, or any renderer downstream.
        if vocab.node_type is NodeType.allergen:
            if polarity is Polarity.avoids and counts[(node_key, polarity)] >= floor:
                allergens.add(node_key)
            continue

        if score < MIN_SCORE or counts[(node_key, polarity)] < floor:
            continue
        surfaced.append(
            ScoredNode(
                key=node_key,
                label=vocab.label,
                node_type=vocab.node_type,
                score=round(score, 4),
                evidence_count=counts[(node_key, polarity)],
                cross_restaurant=foreign.get((node_key, polarity), False),
            )
        )

    profile.suppressed_allergens = frozenset(allergens)
    surfaced.sort(key=lambda n: -n.score)

    for node in surfaced:
        # Diet and spice are singular facts about a person, not list entries —
        # a diner has one diet, not a ranked set of them. Highest score wins,
        # and the rest of that family is dropped rather than listed.
        if node.node_type is NodeType.diet:
            if profile.diet is None:
                profile.diet = node
            continue
        if node.node_type is NodeType.spice_level:
            if profile.spice is None:
                profile.spice = node
            continue
        target = profile.likes if _is_like(scores, node.key) else profile.avoids
        target.append(node)

    profile.shortlist = await _shortlist(db, restaurant_id, profile, scores)
    return profile


def _is_like(scores: dict[tuple[str, Polarity], float], node_key: str) -> bool:
    return scores.get((node_key, Polarity.likes), 0.0) >= scores.get(
        (node_key, Polarity.avoids), 0.0
    )


async def _shortlist(
    db: AsyncSession,
    restaurant_id: int,
    profile: TasteProfile,
    scores: dict[tuple[str, Polarity], float],
) -> list[tuple[int, str]]:
    """Rank THIS restaurant's dishes against the profile. Deterministic.

    The model never picks the dishes. It is handed a list computed here and told
    to phrase it — the same division `ReplyComposer` already enforces for prices
    and totals, applied to recommendations.

    Reads only `restaurant_id`'s own edges, so a diner's history cannot surface
    another tenant's dish even in principle.
    """
    rows = (
        (
            await db.execute(
                select(MenuItemTasteEdge, MenuItem.name, MenuItem.available)
                .join(MenuItem, MenuItem.id == MenuItemTasteEdge.menu_item_id)
                .where(MenuItemTasteEdge.restaurant_id == restaurant_id)
            )
        )
        .all()
    )
    if not rows:
        return []

    by_item: dict[int, dict[str, float]] = {}
    names: dict[int, str] = {}
    unavailable: set[int] = set()
    for edge, name, available in rows:
        by_item.setdefault(edge.menu_item_id, {})[edge.node_key] = edge.weight
        names[edge.menu_item_id] = name
        if not available:
            unavailable.add(edge.menu_item_id)

    liked = {
        node.key: node.score
        for node in (*profile.likes, *( [profile.spice] if profile.spice else [] ))
    }
    avoided = {node.key: node.score for node in profile.avoids}

    ranked: list[tuple[float, int, str]] = []
    for item_id, item_edges in by_item.items():
        if item_id in unavailable:
            continue

        # HARD CONSTRAINTS FILTER, NEVER SCORE. A vegetarian must not be
        # recommended chicken because the taste match was strong enough to
        # outweigh it — a preference may reorder what someone can eat, never
        # widen it. Same reason allergens sit here rather than in the sum.
        if profile.suppressed_allergens & item_edges.keys():
            continue
        if profile.diet is not None and profile.diet.key == "veg" and (
            "non-veg" in item_edges
        ):
            continue
        if any(item_edges.get(key, 0.0) > 0 for key in avoided):
            continue

        score = sum(
            weight * liked[key] for key, weight in item_edges.items() if key in liked
        )
        if score > 0:
            ranked.append((score, item_id, names[item_id]))

    ranked.sort(key=lambda r: (-r[0], r[2]))
    return [(item_id, name) for _s, item_id, name in ranked[:SHORTLIST_SIZE]]
