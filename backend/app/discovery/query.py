"""What did the diner actually ask for?

`GET /api/discovery/search` is a type-ahead: the diner types `biryani` and the
string they typed IS the query. The chat surface is not like that. "Something
spicy, under ₹400" contains no searchable noun at all, and handed to a LIKE
query it matches nothing — the completeness rule in `_fuzzy_hit` requires every
word to find a near-match, so a sentence is reliably worse than a word.

So a sentence is parsed into a `Craving` before it reaches the database:
keywords to match on, and constraints to filter by.

WHY THIS IS MECHANICAL AND NOT A MODEL CALL. An LLM would extract these better.
It would also double the prompt bill on a public endpoint — README §2's third
trap records the classifier prompt at ~6,760 tokens and calls it most of the
cost, and §32 rejected a second extraction call for buttons on exactly this
ground. This runs in microseconds, costs nothing, and is exhaustively testable,
which the model version would not be.

WHY THE FILTERS EARN THEIR PLACE. Three of the four opening prompts the empty
state puts in front of a diner — "Something spicy, under ₹400", "Vegetarian
dinner for two", "A light dinner, nothing heavy" — carry no keyword a menu
could be searched for. A keyword-only parser shows an empty result for the
buttons the page itself offers.

Deliberately conservative throughout. A craving this cannot read comes back
empty, and an empty craving means "do not search" — no cards, and the model
asks a clarifying question, which is the behaviour the surface already had.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from app.core.similarity import fold

# How many keywords are worth running. Each one is a separate pair of queries,
# and a diner who has typed five distinct nouns is describing a shopping list
# rather than a craving.
MAX_TERMS = 4

# Below this a token carries no meaning worth a table scan; `MIN_QUERY` in the
# HTTP layer says the same thing about the raw string.
MIN_TERM_LENGTH = 3

# A price ceiling in rupees above this is not a ceiling, it is a typo or a
# phone number that survived folding.
MAX_PLAUSIBLE_RUPEES = 100_000

# Words that describe the asking rather than the food. Closed set, kept as data
# rather than grown into a regex: every entry here is a word that would
# otherwise be sent to the database as a dish name.
#
# The romanised Hindi/Telugu entries are not decoration. This surface answers
# in the diner's own script by design (README §30), so "kuch spicy chahiye" is
# an ordinary message here, not an edge case.
STOPWORDS = frozenset(
    """
    a an the and or but of for from to in on at by with without
    i me my we us our you your it its this that these those there here
    is am are was were be been being do does did doing done
    have has had having will would shall should can could may might must
    want wants wanted need needs needed like likes liked feel feeling
    get gets got give show find finding look looking search searching
    order ready craving crave fancy fancying eat eating eats food foods
    dish dishes meal meals place places restaurant restaurants kitchen
    kitchens spot spots joint joints option options something anything
    nothing everything nothin somethin anythin too also else other
    another again still even just only both either neither
    some any thing things good best better nice great top famous popular
    recommend recommends recommended recommendation suggestions suggest
    near nearby close closest around here far away distance
    now today tonight evening morning afternoon night lunch dinner
    breakfast brunch snack snacks supper time
    please kindly thanks thank hey hi hello ok okay yes no
    one two three four five six people person couple family friends
    someone everyone anybody somebody
    open delivery deliver takeaway pickup dine
    really very quite pretty bit little much more most less least
    what which where who how why when
    kuch kucch chahiye chaiye hai hain karo kar do dena de acha accha
    achha bahut bohot thoda zyada khana khaana peena batao bata
    kavali kavali kavalani emaina emi cheppu manchi chala inka
    """.split()
)

# Prefixed form: "under ₹400", "below 300", "upto rs 250", "not more than 500".
# The currency symbol is already gone by the time this runs — `fold` strips
# every non-word character — so it is matched as an optional word, not a glyph.
_PRICE_PREFIX = re.compile(
    r"\b(?:under|below|less\s+than|lesser\s+than|upto|up\s+to|within|max|"
    r"maximum|cheaper\s+than|not\s+more\s+than|no\s+more\s+than|budget\s+of)\s+"
    r"(?:rs|inr|rupees?)?\s*(\d{2,6})\b"
)
# Suffixed form: "400 or less", "₹300 and under".
_PRICE_SUFFIX = re.compile(
    r"\b(\d{2,6})\s*(?:rs|inr|rupees?)?\s+(?:or|and)\s+(?:less|below|under|cheaper)\b"
)

# Negation is checked FIRST and consumes its words, so "not spicy" can never
# fall through and be read as "spicy" by the pattern below it. That ordering is
# the whole correctness argument here: getting it backwards serves a chilli
# dish to someone who asked to avoid one.
_MILD = re.compile(
    r"\b(?:not|non|no|nothing|less|lightly|barely)\s+(?:too\s+|very\s+|so\s+)?"
    r"(?:spicy|spiced|hot|fiery|masaledar|teekha|tikha)\b"
    r"|\bmild(?:ly)?\b|\bkam\s+masala\b|\bless\s+masala\b"
)
_HOT = re.compile(
    r"\b(?:spicy|spiced|hot|fiery|masaledar|teekha|tikha|kaaram|karam|"
    r"chilli|chillies|chilly)\b"
)

# "non veg" contains "veg", so it is matched and blanked before the veg pattern
# ever runs.
_NONVEG = re.compile(r"\bnon\s*veg(?:etarian)?\b|\bnonveg\b|\bmansahari\b")
_VEG = re.compile(
    r"\bveg(?:etarian)?\b|\bpure\s+veg\b|\bshakahari\b|\bno\s+meat\b|"
    r"\bmeat\s*less\b|\bvegan\b"
)


@dataclass(frozen=True)
class Craving:
    """What to search for, and what to insist on.

    `terms` are matched — a dish or a kitchen has to look like one of them.
    The rest are constraints, and per README §26 a constraint FILTERS rather
    than scores: a diner who said vegetarian is not shown a chicken dish
    ranked slightly lower.
    """

    terms: tuple[str, ...] = ()
    veg: bool | None = None
    max_price_paise: int | None = None
    spice: str | None = None

    def is_empty(self) -> bool:
        """Nothing to search on, so nothing should be searched.

        Distinct from "searched and found nothing": this one costs no query.
        """
        return not self.terms and self.veg is None and (
            self.max_price_paise is None and self.spice is None
        )


def parse(message: str) -> Craving:
    """Read a craving out of a sentence. Never raises; never guesses."""
    text = fold(message)
    if not text:
        return Craving()

    text, max_price_paise = _take_price(text)
    text, spice = _take_spice(text)
    text, veg = _take_veg(text)

    return Craving(
        terms=_terms(text),
        veg=veg,
        max_price_paise=max_price_paise,
        spice=spice,
    )


def _take_price(text: str) -> tuple[str, int | None]:
    """Pull a price ceiling out, and remove the words that expressed it.

    A bare "₹400" is NOT read as a ceiling. "Biryani for 400" could as easily
    mean four hundred people as four hundred rupees, and a filter invented from
    an ambiguous number silently hides the results a diner asked for.
    """
    found: list[int] = []

    for pattern in (_PRICE_PREFIX, _PRICE_SUFFIX):
        # `finditer`, not `search`: "under 500 and below 300" states two
        # ceilings and means the lower one. Reading only the first is how a
        # diner who corrected themselves mid-sentence gets the number they
        # rejected.
        found += [
            value
            for match in pattern.finditer(text)
            if 0 < (value := int(match.group(1))) <= MAX_PLAUSIBLE_RUPEES
        ]
        text = pattern.sub(" ", text)

    return text, min(found) * 100 if found else None


def _take_spice(text: str) -> tuple[str, str | None]:
    """Negation first — see the comment on `_MILD`."""
    if _MILD.search(text):
        return _HOT.sub(" ", _MILD.sub(" ", text)), "mild"
    if _HOT.search(text):
        return _HOT.sub(" ", text), "hot"
    return text, None


def _take_veg(text: str) -> tuple[str, bool | None]:
    if _NONVEG.search(text):
        return _VEG.sub(" ", _NONVEG.sub(" ", text)), False
    if _VEG.search(text):
        return _VEG.sub(" ", text), True
    return text, None


# A token a menu could hold. `fold` does not transliterate — it says so — so a
# Telugu or Devanagari word survives it intact and reaches the database looking
# exactly like a search term.
#
# ⚠️ THIS IS THE ONE FAILURE IN HERE THAT WAS INVISIBLE RATHER THAN EMPTY, and
# it broke the promise README §30 makes about answering in the diner's own
# script. "నాకు కారంగా ఏదైనా కావాలి" is a perfectly ordinary message on this
# surface; folded, it stayed Telugu, and `_fuzzy_hit`'s completeness rule then
# required every one of those words to near-match a Latin menu name. Nothing
# ever did, so the diner was told "nothing within 5 km of you just yet" — the
# market blamed for a parser's limit, with no error anywhere to say otherwise.
#
# Dropping them is not a loss of capability: it turns a confidently wrong
# search into an EMPTY craving, which this module's contract already covers —
# "an empty craving means do not search". `app/platform_bot/understand.py`
# reads that emptiness as the signal to romanise the message with a model,
# which is the only way a Telugu craving can reach a Latin menu at all.
_LATIN = re.compile(r"[a-z]")


def _searchable(token: str) -> bool:
    """Could a menu written in English plausibly contain this token?"""
    return bool(_LATIN.search(token))


def _terms(text: str) -> tuple[str, ...]:
    """Whatever is left that a menu could plausibly be searched for.

    Order is preserved rather than sorted: a diner writes the thing they want
    first, so when the cap bites it should keep the head of the sentence.
    """
    seen: list[str] = []
    for token in text.split():
        if len(token) < MIN_TERM_LENGTH or token.isdigit():
            continue
        if not _searchable(token):
            continue
        if token in STOPWORDS or token in seen:
            continue
        seen.append(token)
        if len(seen) == MAX_TERMS:
            break
    return tuple(seen)
