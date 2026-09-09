"""Deterministic argument extraction: how many, and of what.

Phase 6 of the plan allows a model here. This implementation does not use one,
because measurement said it would not pay: the router already costs p50 ~1.9s on
the WhatsApp path, a second model call would roughly double that, and the
arguments being extracted are a small integer and a dish name that must be
validated against the menu anyway.

So extraction is regex and number words, and it is allowed to fail. When it
returns no quantity or no reference, that is not an error — the resolver's
pronoun ladder handles a missing reference, and a missing quantity defaults by
operation. A model can be added behind this later for the residue; the interface
returns `CartProposal`, so nothing downstream would change.

What this module must never do is invent. It returns the diner's own words as
`item_reference`; turning words into a `menu_item_id` is the resolver's job
against the real menu.
"""

from __future__ import annotations

import re

from app.cart.commands import MAX_QUANTITY, CartOperation, CartProposal
from app.cart.infer import split_modifiers

# Number words across the three languages the router supports, romanised and in
# script. Only 1-10 plus a few round numbers: beyond that diners type digits.
_NUMBERS: dict[str, int] = {
    "one": 1, "two": 2, "three": 3, "four": 4, "five": 5,
    "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10,
    "a": 1, "an": 1, "couple": 2, "dozen": 12,
    # Hindi
    "ek": 1, "do": 2, "teen": 3, "char": 4, "chaar": 4, "paanch": 5, "panch": 5,
    "chhe": 6, "che": 6, "saat": 7, "aath": 8, "nau": 9, "das": 10,
    "एक": 1, "दो": 2, "तीन": 3, "चार": 4, "पांच": 5, "पाँच": 5,
    # Telugu
    "okati": 1, "oka": 1, "rendu": 2, "moodu": 3, "mudu": 3, "nalugu": 4,
    "aidu": 5, "ayidu": 5, "aaru": 6, "edu": 7, "enimidi": 8, "tommidi": 9,
    "padi": 10,
    "ఒకటి": 1, "ఒక": 1, "రెండు": 2, "మూడు": 3, "నాలుగు": 4, "ఐదు": 5,
}

# Verbs and particles that signal the operation rather than the dish. Removed
# before the remainder is treated as an item reference.
_OPERATION_WORDS = re.compile(
    r"\b("
    r"add|put|get|want|need|bring|order|include|"
    r"remove|delete|drop|cancel|take\s+off|take\s+out|"
    # Whole phrases first — "changed my mind about the naan" left "changed mind
    # about naan" as the item reference, which subset-matched nothing.
    r"changed\s+my\s+mind\s+about|changed\s+my\s+mind|"
    r"make|change|changed|update|set|reduce|increase|"
    r"daal\s*do|daalo|daal|dal\s*do|add\s*kar\s*do|add\s*karo|chahiye|chaiye|"
    r"hata\s*do|hatao|hata|nikal\s*do|nikalo|kam\s*kar|"
    r"kar\s*do|kardo|karo|"
    r"cheyyi|cheyyandi|cheyandi|cheyyandee|cheyi|chey|"
    r"veyi|vey|teesey|teisey|thaggincu|"
    r"pls|please|bhai|anna|yaar|akka|na\b"
    r")\b",
    re.IGNORECASE,
)

# "clear the cart" / "empty it" — a whole-cart wipe rather than one line.
_CLEAR = re.compile(
    r"\b(clear|empty|reset|remove\s+(all|everything)|delete\s+(all|everything)|"
    r"sab\s*(hata|nikal|delete)|khali\s*kar|"
    r"anni\s*(teisey|teesey|thisey)|cart\s*khali)\b",
    re.IGNORECASE,
)

_TO_QUANTITY = re.compile(
    r"\b(?:to|=|as)\s+(\d{1,2})\b|\bmake\s+it\s+(\d{1,2})\b", re.IGNORECASE
)


def looks_like_clear(message: str) -> bool:
    """Whether a remove is aimed at the whole cart rather than one line."""
    return bool(_CLEAR.search(message or ""))


def looks_like_cart_operation(text: str | None) -> bool:
    """Whether this reads as a request to change the cart.

    ⚠️ IT EXISTS TO STOP AN ORDER BEING GEOCODED. While a diner is being asked
    for their address, `app/api/webhooks.py` routes every typed message to
    `AddressNavigation.typed`, whose only test is
    `chat/address.py:looks_like_an_address` — which is **length alone**, ten
    characters. "also add two naans" is eighteen, so it was sent to Google
    Places as an address, matched nothing, and came back as "I couldn't find
    that address on the map." The food was never added and the diner was told
    their order was an unfindable street.

    ⚠️ AN OPERATION WORD, NEVER A NUMBER WORD. `_NUMBERS` contains "one" and
    "a", which appear in real addresses ("One Horizon Center") — keying on
    those would send genuine addresses to the cart pipeline, which is the same
    bug pointing the other way. A verb is the signal: an address does not ask
    for anything.

    Reuses `_OPERATION_WORDS` rather than restating it, so a phrase added for
    extraction is understood here too. `\b` matters — it is why "address"
    does not match "add".
    """
    return bool(text) and _OPERATION_WORDS.search(text.casefold()) is not None


def extract_quantity(message: str) -> int | None:
    """The count the diner asked for, or None if they did not say one.

    Prefers an explicit "to N" / "make it N" over a bare number, so "change the
    2 biryanis to 1" yields 1 rather than 2.
    """
    text = message or ""

    explicit = _TO_QUANTITY.search(text)
    if explicit:
        value = int(next(g for g in explicit.groups() if g))
        return value if 1 <= value <= MAX_QUANTITY else None

    digits = re.search(r"\b(\d{1,2})\b", text)
    if digits:
        value = int(digits.group(1))
        return value if 1 <= value <= MAX_QUANTITY else None

    for word in re.findall(r"[^\W\d_]+", text.lower(), re.UNICODE):
        if word in _NUMBERS:
            value = _NUMBERS[word]
            return value if 1 <= value <= MAX_QUANTITY else None
    return None


def extract_item_reference(message: str) -> str | None:
    """The diner's own words for the dish, with operation words stripped.

    Returns their phrasing, never a menu id — resolution against the real menu
    happens in `ReferentResolver`. Returning None means "they did not name
    anything", which the resolver treats as a reference to be resolved from
    context rather than as a failure.
    """
    text = _OPERATION_WORDS.sub(" ", message or "")
    # Digits are deliberately NOT stripped here. "Chicken 65" is a dish, and
    # removing every number turned it into "chicken", which matches Butter
    # Chicken too. `ReferentResolver._match` drops numbers that are not part of
    # any menu name — it is the layer that knows the menu.
    for word, _ in _NUMBERS.items():
        text = re.sub(rf"\b{re.escape(word)}\b", " ", text, flags=re.IGNORECASE)
    text = re.sub(r"[^\w\s]", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text or None


def propose(
    message: str, operation: CartOperation, quantity_hint: int | None = None
) -> CartProposal:
    """Build the unresolved proposal for a message the router already classified.

    `quantity_hint` lets a caller that already parsed a count (an interactive
    button payload, say) skip the text parsing.
    """
    if operation is CartOperation.remove and looks_like_clear(message):
        return CartProposal(operation=CartOperation.clear)

    quantity = quantity_hint if quantity_hint is not None else extract_quantity(message)
    reference = extract_item_reference(message)

    if operation is CartOperation.add:
        # "add biryani" with no number means one, which is unambiguous. Guessing
        # a quantity is safe in a way that guessing an item never is.
        quantity = quantity or 1
    elif operation is CartOperation.update and quantity is None:
        # "make it" with no number is not an update anyone can perform. Leave it
        # unset so the pipeline asks rather than inventing a target quantity.
        quantity = None

    # "peri peri burrito with extra cheese" is a dish AND a request about it.
    # The resolver requires every reference token to appear in the item's name,
    # so the tail would make the whole thing match nothing — the dish would be
    # unresolvable rather than merely uncustomized.
    head, modifiers = split_modifiers(reference)

    return CartProposal(
        operation=operation,
        item_reference=head or reference,
        quantity=quantity,
        modifier_text=modifiers[:200],
    )
