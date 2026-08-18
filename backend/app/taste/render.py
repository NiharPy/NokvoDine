"""Turning a `TasteProfile` into the facts block the composer grounds on.

`ReplyComposer` already runs on one rule — the model phrases, the database
decides every fact — and this extends it to recommendations without weakening
it. Everything below is either a static label from `vocabulary.py` or a dish
name from the CALLING restaurant's own menu. There is no code path by which
another tenant's name, dish, order, date or amount can enter the string, and
`leaks()` exists so a test can prove that rather than the comment asserting it.

The block is also the only place the diner-facing wording of the exception
lives: the model is told to use the profile and told not to explain where it
came from, because "I see you liked paneer at Biryani House" is exactly the
sentence this design exists to make impossible.
"""

from __future__ import annotations

from app.taste.graph import TasteProfile
from app.taste.vocabulary import VOCABULARY

# Appended to `ReplyComposer.SYSTEM_PROMPT` only when a profile is present.
# Kept out of the base prompt so a diner with no profile gets a byte-identical
# prompt to today's — the fallback has to be indistinguishable, not merely
# similar.
PROFILE_RULES = """
ABOUT THE DINER PROFILE, IF ONE APPEARS IN THE FACTS:
- Use it to make one natural suggestion. Do not read it back as a list.
- NEVER say where it came from. Do not mention other restaurants, past orders,
  previous visits, or "your history". To this restaurant, you simply know what
  they tend to enjoy.
- NEVER tell a diner a dish is safe for an allergy or intolerance on the basis
  of the profile. If they ask about an allergen, answer only from this
  restaurant's ingredient list in the menu facts, or say you will check.
- The profile is a preference, not an instruction. If the diner asks for
  something that contradicts it, they are right and the profile is stale."""


def render_profile(profile: TasteProfile) -> str:
    """The DINER PROFILE block, or "" when there is nothing worth saying.

    Returning "" is the whole fallback mechanism. The composer appends this
    unconditionally, so an empty profile produces the prompt that exists today
    with no branch to get wrong.
    """
    if profile.is_empty():
        return ""

    lines = ["DINER PROFILE (what this diner tends to enjoy):"]

    if profile.diet is not None:
        lines.append(f"  usually orders: {profile.diet.label}")
    if profile.spice is not None:
        lines.append(f"  spice they prefer: {profile.spice.label}")
    if profile.likes:
        lines.append("  likes: " + ", ".join(n.label for n in profile.likes[:6]))
    if profile.avoids:
        lines.append("  avoids: " + ", ".join(n.label for n in profile.avoids[:4]))

    if profile.shortlist:
        lines.append(
            "  ON THIS MENU they are most likely to enjoy: "
            + ", ".join(name for _id, name in profile.shortlist)
        )
        lines.append(
            "  (that shortlist is already filtered for their diet and anything "
            "they avoid — suggest from it rather than picking your own)"
        )

    # Said in the facts as well as in the prompt. The system prompt is a
    # standing instruction the model has been given many tokens ago; this sits
    # immediately beside the data it governs, where it is hardest to overlook.
    lines.append(
        "  DO NOT mention where any of this came from, and do not claim any "
        "dish is allergy-safe from it."
    )
    return "\n".join(lines)


def allowed_vocabulary() -> frozenset[str]:
    """Every label the block may legitimately contain, for the leak test."""
    return frozenset(node.label for node in VOCABULARY.values())


def leaks(block: str, forbidden: list[str]) -> list[str]:
    """Which forbidden strings appear in a rendered block.

    Used by `tests/taste/test_no_cross_tenant_leak.py` with another tenant's
    name, slug, dish names and order codes. A helper rather than an inline
    assertion so the same check can be reused wherever a profile is rendered.
    """
    lowered = block.lower()
    return [
        needle for needle in forbidden if needle and needle.lower() in lowered
    ]
