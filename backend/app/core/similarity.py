"""Same word, spelled differently.

Extracted from `app/cart/resolver.py`, which measured these numbers against the
real menu and still owns the reasoning (README §25). It lives here because the
discovery search needs exactly the same judgement and a second copy of a
measured threshold is a second copy that can drift silently — the resolver's
test re-derives the gap from `menu.json`, and that test must guard every user
of the number, not just the one it was written for.

For Indic-language diners this spelling variance is the norm, not an edge case:
biriyani/biryani, kolhapuri/kohlapuri, jamun/jamoon, tandoori/tanduri.
"""

from __future__ import annotations

import difflib
import re
import unicodedata

# How close two words must be to count as the same dish, spelled differently.
#
# Measured, not guessed. Real transliteration variants a diner types bottom out
# at 0.727. The closest pair of genuinely DIFFERENT menu words, biryani/phirni,
# tops out at 0.615. 0.70 sits in that gap.
#
# Re-run `tests/cart/test_resolver.py::test_the_similarity_threshold_separates_
# this_menu` after changing the menu: the gap is a property of these words, and
# a new dish could narrow it.
SIMILAR_ENOUGH = 0.70

# Below this length a single character is too much of the word for similarity
# to mean anything: "dal" and "dahi" would match, and so would "65" and "6".
MIN_FUZZY_LENGTH = 4


def similar(a: str, b: str, max_length_gap: int | None = None) -> bool:
    """Same word, spelled differently — not a different word that looks alike.

    `max_length_gap` adds a second, independent test: how far apart the two
    words are in LENGTH. It exists because ratio alone provably cannot separate
    some pairs — measured against this data:

        biryani / irani     0.833   different words
        jamoon  / jamun     0.727   same word, spelled differently

    No threshold sits between those, so raising `SIMILAR_ENOUGH` cannot fix a
    false match on "irani" without destroying a true one on "jamun".
    `SequenceMatcher` is generous when a short word is nearly a subsequence of
    a longer one, which is exactly that failure.

    Length is the discriminator ratio lacks. A transliteration variant respells
    a word without changing how long it is — biriyani/biryani, jamoon/jamun,
    decan/deccan, tanduri/tandoori and hyderbadi/hyderabadi all differ by at
    most ONE character — while irani/biryani differs by two and irani/biriyani
    by three.

    Left as None by default, so the cart resolver's behaviour is unchanged: it
    was measured against dish words alone, where no such pair exists.
    """
    if a == b:
        return True
    if len(a) < MIN_FUZZY_LENGTH or len(b) < MIN_FUZZY_LENGTH:
        return False
    if max_length_gap is not None and abs(len(a) - len(b)) > max_length_gap:
        return False
    return difflib.SequenceMatcher(None, a, b).ratio() >= SIMILAR_ENOUGH


def fold(text: str) -> str:
    """Lowercase, strip accents and punctuation, collapse whitespace.

    Deliberately conservative: no stemming, no transliteration. Fuzzy matching
    that is too clever is how "mutton" starts matching "button".
    """
    text = unicodedata.normalize("NFKD", text or "")
    text = "".join(c for c in text if not unicodedata.combining(c))
    text = re.sub(r"[^\w\s]", " ", text.lower())
    return re.sub(r"\s+", " ", text).strip()
