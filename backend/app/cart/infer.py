"""Guessing which options a diner meant, so the flow opens with them ticked.

WHAT THIS IS ALLOWED TO DO, AND WHAT IT IS NOT. It reads the diner's own words
and returns **option ids** to pre-tick. It never adds anything, never prices
anything, and its output is always shown to the diner before it counts —
`price_options` reads the money out of the database after they confirm. A wrong
guess here costs a tap, never a rupee, and that boundary is why inference is
allowed on this path at all (README §5).

⚠️ NEGATION IS CONSUMED FIRST, AND GETTING IT BACKWARDS COSTS MONEY. "no onions"
names onions, and a naive substring match would pre-tick an *Onions* option in
an "Extra fillings" group — charging for the thing the diner asked to leave out.
`app/discovery/query.py` records the same rule for spice: "Negation is checked
FIRST and consumes its words … getting it backwards serves a chilli dish to
someone who asked to avoid one." Negated segments are dropped entirely; nothing
is inferred from them in either direction.

WHY MATCHING IS DUMB ON PURPOSE. The candidate set is one dish's own option
names — usually a dozen short strings — so a token-subset test against a closed
set does the job. No model is involved, which is the point: a model in this path
would be a model one step from a price.
"""

from __future__ import annotations

import re

#: Where the dish's name ends and its modifiers begin. Split on the first of
#: these, so "peri peri burrito with extra cheese" resolves the burrito from the
#: head and infers from the tail — the resolver requires every reference token
#: to appear in the item's name, so the tail would otherwise match nothing at all.
_SPLIT = re.compile(
    r"\b(?:with|without|w/|add|plus|extra|no|hold|minus|sans)\b", re.IGNORECASE
)

#: Segment separators inside the modifier tail. "cheese and guac, no onions" is
#: three segments, and only the negated one is dropped.
_SEGMENT = re.compile(r"\band\b|[,&+]|\bplus\b", re.IGNORECASE)

#: A segment introduced by one of these asks for the thing to be ABSENT.
_NEGATIVE = re.compile(r"^\s*(?:no|without|w/o|hold(?:\s+the)?|minus|sans)\b", re.IGNORECASE)

#: Words that carry no dish or option meaning. Deliberately tiny — this list
#: only has to survive one dish's option names, unlike the resolver's, which has
#: to survive an entire menu.
_NOISE = frozenset({"a", "an", "the", "some", "of", "please", "pls", "extra", "more"})


def split_modifiers(reference: str | None) -> tuple[str, str]:
    """`"burrito with extra cheese"` -> `("burrito", "extra cheese")`.

    The head goes to the resolver, which matches it against the menu. The tail
    is only meaningful once a dish is known, because an option name means
    nothing without one.
    """
    text = " ".join(str(reference or "").split())
    if not text:
        return "", ""
    match = _SPLIT.search(text)
    if match is None:
        return text, ""
    return text[: match.start()].strip(), text[match.start() :].strip()


def _tokens(text: str) -> set[str]:
    words = re.sub(r"[^\w\s]", " ", text.casefold()).split()
    return {w for w in words if w and w not in _NOISE}


def positive_segments(modifiers: str) -> list[str]:
    """The parts asking for something, with the negated parts removed.

    A leading negation applies to its own segment only: in "extra cheese, no
    onions" the cheese survives and the onions do not.
    """
    if not modifiers:
        return []

    out: list[str] = []
    for raw in _SEGMENT.split(modifiers):
        segment = " ".join((raw or "").split())
        if not segment:
            continue
        if _NEGATIVE.match(segment):
            continue
        # Strip a leading positive marker so "with cheese" matches "Cheese".
        out.append(_SPLIT.sub(" ", segment).strip())
    return [s for s in out if s]


def infer_options(groups: list, modifiers: str) -> dict[str, str]:
    """Modifier text + this dish's groups -> `{group_id: "id" | "id+id"}`.

    An option matches when every word of its NAME appears in a segment — not
    the other way round. "cheese" must not select "Cheese and jalapenos",
    because the diner named one thing and would be charged for two; "extra
    cheddar cheese" selecting "Cheddar cheese" is the direction that is safe.

    Respects each group's `max_select`, so an over-eager guess cannot produce a
    selection `price_options` would refuse — the diner would see the refusal and
    have no idea what caused it.

    Unavailable options are never inferred. Offering a pre-ticked choice that
    the same request will then refuse is worse than not guessing.
    """
    from app.cart.options import selection_for

    segments = [_tokens(s) for s in positive_segments(modifiers)]
    if not segments:
        return {}

    chosen: dict[str, str] = {}
    for group in groups:
        picked: list[int] = []
        for option in group.options:
            if not option.available:
                continue
            name = _tokens(option.name)
            if name and any(name <= segment for segment in segments):
                picked.append(option.id)
        if picked:
            chosen[str(group.id)] = selection_for(picked[: group.max_select])
    return chosen
