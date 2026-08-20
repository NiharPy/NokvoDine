"""Language and script handling, shared by every surface that answers a diner.

Extracted from `app/chat/composer.py` on 2026-08-19, unchanged in substance,
because `app/chat/api.py` did not have it and demonstrably needed it: asked
"Best biryani near me" in English, the web chat answered in Telugu script. The
comment that has sat above `LANGUAGES` since it was written predicted exactly
that — a model "drifts to Telugu for an English question when left to infer it
from the text" — so the fix was never a new idea, only one that had been
applied in one place and not the other.

That is the whole reason this is a module rather than a second copy. Two
surfaces answering the same diner in the same languages must not drift apart,
and a copied constant drifts the moment one caller learns something the other
does not.
"""

from __future__ import annotations

import re

# Naming the language is not enough on its own — see the romanised entries.
# A model left to infer the register from the diner's text will sometimes pick
# a different script, which reads as a broken product rather than a
# translation quirk.
LANGUAGES = {
    "en": "English",
    "hi": "Hindi, in Devanagari script",
    "te": "Telugu, in Telugu script",
    # Naming the register was not enough: deepseek-flash answered "biryani entha
    # anna" in Telugu script. Constraining the CHARACTER SET is much harder to
    # ignore than the word "romanised".
    "hi-en": (
        "romanised Hinglish — Hindi words spelled in LATIN CHARACTERS ONLY, "
        "the way the diner typed them. Do not use Devanagari."
    ),
    "te-en": (
        "romanised Tenglish — Telugu words spelled in LATIN CHARACTERS ONLY, "
        "the way the diner typed them. Do not use Telugu script."
    ),
    "mx": "the same mix of languages and scripts the diner used",
    "mixed": "the same mix of languages and scripts the diner used",
    "und": "the same language and script the diner used",
}

# Registers that must come back in Latin characters, and what must not appear.
ROMANISED = frozenset({"hi-en", "te-en"})
NON_LATIN = re.compile(r"[ऀ-ॿఀ-౿]")  # Devanagari, Telugu


def describe(language: str) -> str:
    """The instruction fragment naming the register to answer in."""
    return LANGUAGES.get(language, LANGUAGES["und"])


def instruction(language: str) -> str:
    """A complete system-message line pinning the reply's language.

    Every surface that calls a model on a diner's behalf should send this. The
    router has already detected the language; not passing it on means asking
    the model to re-derive something we already know, and it sometimes gets a
    different answer than we did.
    """
    return f"LANGUAGE: reply in {describe(language)}."


def violates_script(text: str, language: str) -> bool:
    """Did a romanised register come back in Indic script?

    Cheap to check and worth checking: the models comply most of the time and
    not always — the same run-to-run variance measured on the classifier (19% of
    labels change between identical runs). A prompt cannot make this
    deterministic, so it is verified rather than trusted.
    """
    return language in ROMANISED and bool(NON_LATIN.search(text))
