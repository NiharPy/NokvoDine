"""Text normalization, language tagging, and cheap surface signals.

Three jobs, all deliberately shallow:

- `normalize()` produces a stable key for the fast-path cache. It must never
  change *meaning* — no stemming, no stopword removal, no transliteration.
- `detect_language()` labels the message for logging and for the (empty by
  default) language-capability escape hatch. It is script-based, not a real
  language ID model: Devanagari means Hindi, Telugu script means Telugu, and
  Latin script with Indic function words means a romanised mix.
- `count_constraints()` / `looks_multi_intent()` are weak surface signals used
  only to decide whether the LLM tier is worth a call. They never pick an
  intent, which is why they are not the keyword classification the spec rules
  out — no branch anywhere maps a keyword to an intent.

Script detection is used rather than a wordlist because it is exact for
Devanagari and Telugu, and because a wordlist large enough to be accurate for
romanised text would be a second thing to maintain per language.
"""

from __future__ import annotations

import re
import unicodedata

# Unicode blocks, inclusive.
_DEVANAGARI = (0x0900, 0x097F)
_TELUGU = (0x0C00, 0x0C7F)

# Romanised function words marking Hinglish / Tenglish rather than English.
# High-precision only — words unlikely in plain English food chat. "me" and
# "to" are deliberately absent for exactly that reason.
_HINDI_ROMAN = frozenset(
    """kya kaise kitna kitne hai hain nahi nahin mujhe mera meri karo karna
    chahiye acha accha bhej bhejo dedo dena chahta chahti kuch bhi wala wali
    thoda zyada jyada khana kaun konsa kaunsa abhi lekin aur hoga hogi
    pichli baar teekha khaun mann farak dhoondo yaad rakhna""".split()
)

_TELUGU_ROMAN = frozenset(
    """cheyyi cheyi chey cheppu chepu cheppandi cheyyandi kavali kaavali enta
    entha ela ekkada emiti emi edi idi adi naku naaku nenu meeru miru undi
    undha unnaya ledu leda ledhu koncham konchem baga bagundi tinali tindi
    vaddu kaakunda kakunda rendu moodu okati padandi ivvu ivvandi anna
    gatha sari lopu teisey karam""".split()
)

_WORD = re.compile(r"[a-z]+")
_WS = re.compile(r"\s+")
# Strip punctuation but keep the rupee sign — "under ₹500" is a budget signal.
_PUNCT = re.compile(r"[^\w\s₹]", re.UNICODE)
# Separators between digits are deleted rather than spaced, so "1,500" becomes
# "1500" instead of splitting into two numbers. The amount is never parsed —
# only its presence matters — so joining is lossless here and makes "1,500"
# and "1500" share a cache key.
_INTRA_NUMBER = re.compile(r"(?<=\d)[.,](?=\d)")


def normalize(text: str) -> str:
    """Casefold, strip punctuation, collapse whitespace.

    NFKC first so visually identical strings from different keyboards produce
    the same key. All punctuation goes, so "hello, world" and "hello world"
    normalize identically.
    """
    folded = unicodedata.normalize("NFKC", text).casefold().strip()
    folded = _INTRA_NUMBER.sub("", folded)
    folded = _PUNCT.sub(" ", folded)
    return _WS.sub(" ", folded).strip()


def _script_counts(text: str) -> tuple[int, int, int]:
    """(devanagari, telugu, latin) letter counts."""
    deva = telu = latin = 0
    for ch in text:
        if not ch.isalpha():
            continue
        cp = ord(ch)
        if _DEVANAGARI[0] <= cp <= _DEVANAGARI[1]:
            deva += 1
        elif _TELUGU[0] <= cp <= _TELUGU[1]:
            telu += 1
        elif cp < 0x0250:
            latin += 1
    return deva, telu, latin


def detect_language(text: str) -> str:
    """Best-effort tag: en, hi, te, hi-en, te-en, or und.

    A `-en` suffix means code-switching, which is reported but — per the spec —
    must not by itself change the model.
    """
    deva, telu, latin = _script_counts(text)
    if deva + telu + latin == 0:
        return "und"

    # Native script present is decisive; mixed with Latin means switching.
    if deva and telu:
        return "hi-en" if latin else "hi"
    if deva:
        return "hi-en" if latin > deva else "hi"
    if telu:
        return "te-en" if latin > telu else "te"

    words = set(_WORD.findall(normalize(text)))
    hindi_hits = len(words & _HINDI_ROMAN)
    telugu_hits = len(words & _TELUGU_ROMAN)

    if telugu_hits and telugu_hits >= hindi_hits:
        return "te-en"
    if hindi_hits:
        return "hi-en"
    return "en"


_CONJUNCTIONS = frozenset(
    """and also then plus aur और भी mariyu tarvata baad
    after additionally besides""".split()
)

_BUDGET = re.compile(
    r"(₹|rs\.?|rupees?)\s*\d|under\s+\d|below\s+\d|less than\s+\d"
    r"|\d+\s*(ke andar|lopu|loopu)|budget\s+\d"
)
_PARTY = re.compile(r"\b(\d+)\s*(people|person|persons|pax|log|logon|mandi|guests?)\b")
_DIET = re.compile(
    r"\b(veg|vegetarian|non ?veg|vegan|jain|halal|eggless|shakahari)\b"
    r"|शाकाहारी"
)
_SPICE = re.compile(
    r"\b(spicy|mild|hot|teekha|tikha|kaaram|karam|kaakunda|kakunda)\b"
)
_TIME = re.compile(
    r"\b(tonight|tomorrow|today|lunch|dinner|breakfast|kal|aaj|repu|ivala)\b"
)

_CONSTRAINT_FAMILIES = (_BUDGET, _PARTY, _DIET, _SPICE, _TIME)


def count_constraints(text: str) -> int:
    """How many distinct constraint *families* the message mentions.

    Families, not occurrences: "veg and vegan" is one dietary constraint for
    routing purposes. Overcounting would inflate the complexity score and push
    ordinary requests onto expensive models.
    """
    lowered = normalize(text)
    return sum(bool(pattern.search(lowered)) for pattern in _CONSTRAINT_FAMILIES)


MULTI_INTENT_SCORE_THRESHOLD = 2


def multi_intent_score(text: str) -> int:
    """Weak signals that a message carries more than one ask.

    Scored rather than any-of, because individually every one of these is too
    weak. The spec's own worked example — "show me the best biryani under 500,
    add two to my cart and tell me which one I ordered last time" — is 21
    words with one conjunction, one budget and one comma, and it slipped under
    every single-signal threshold. Together they are unambiguous.
    """
    words = normalize(text).split()

    score = 0
    if len(words) >= 16:
        score += 1
    # Capped: a list of items shouldn't outweigh every other signal.
    score += min(2, sum(w in _CONJUNCTIONS for w in words))
    if count_constraints(text) >= 1:
        score += 1
    if "," in text or ";" in text:
        score += 1
    return score


def looks_multi_intent(text: str) -> bool:
    """Should the LLM tier get a look at this?

    A false positive costs one phi-4-mini call; a false negative just means the
    embedding tier's single-intent answer stands. Tuned to favour the former.
    """
    return multi_intent_score(text) >= MULTI_INTENT_SCORE_THRESHOLD
