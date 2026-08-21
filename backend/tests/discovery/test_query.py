"""`app.discovery.query.parse` — reading a craving out of a sentence.

Pure, so these are the cheapest tests in the suite and there is no excuse for
sampling. The two properties worth being ruthless about:

  * a constraint the parser INVENTS silently hides food the diner asked for;
  * a NEGATION the parser misses serves a chilli dish to someone avoiding one.

Everything else here degrades to "no cards", which the surface handles.
"""

from __future__ import annotations

import pytest

from app.discovery.query import Craving, parse


def test_the_openers_this_surface_advertises_all_parse():
    """The four prompts `/dine`'s empty state puts in front of a diner.

    Three of them contain no searchable noun at all, which is the entire
    argument for parsing filters rather than just keywords: a keyword-only
    parser returns nothing for three of the four buttons the page offers.
    """
    assert parse("Best biryani near me").terms == ("biryani",)

    spicy = parse("Something spicy, under ₹400")
    assert spicy.terms == ()
    assert spicy.spice == "hot"
    assert spicy.max_price_paise == 40000

    veg = parse("Vegetarian dinner for two")
    assert veg.veg is True
    assert veg.terms == ()

    # The fourth has neither keyword nor constraint this can read, and comes
    # back as words that will simply match nothing. That is the honest
    # outcome, not a bug: no cards, and the model asks what they mean.
    light = parse("A light dinner, nothing heavy")
    assert light.veg is None and light.spice is None


@pytest.mark.parametrize(
    "message, paise",
    [
        ("under 400", 40000),
        ("under ₹400", 40000),
        ("below rs 300", 30000),
        ("upto 250", 25000),
        ("up to inr 250", 25000),
        ("within 500", 50000),
        ("less than 900", 90000),
        ("not more than 350", 35000),
        ("cheaper than 200", 20000),
        ("400 or less", 40000),
        ("300 rupees and under", 30000),
    ],
)
def test_every_way_a_diner_writes_a_ceiling(message, paise):
    assert parse(f"biryani {message}").max_price_paise == paise
    assert parse(f"biryani {message}").terms == ("biryani",)


def test_a_bare_number_is_not_a_ceiling():
    """"Biryani for 400" could as easily be four hundred people.

    A filter invented from an ambiguous number hides results the diner asked
    for, and does it silently — there is no way for them to tell it happened.
    """
    assert parse("biryani for 400").max_price_paise is None
    assert parse("dosa 500").max_price_paise is None


def test_an_implausible_ceiling_is_ignored():
    assert parse("under 9999999").max_price_paise is None


def test_the_lowest_ceiling_wins_when_two_are_written():
    assert parse("under 500 and below 300").max_price_paise == 30000


@pytest.mark.parametrize(
    "message",
    [
        "not spicy",
        "not too spicy",
        "nothing spicy",
        "no spicy food",
        "less spicy please",
        "mild curry",
        "not very hot",
    ],
)
def test_negation_beats_the_word_it_negates(message):
    """The one that must never invert.

    "not spicy" contains "spicy", so a parser that checks for heat first reads
    this backwards and serves a chilli dish to the diner who asked to avoid
    one. Negation is matched and consumed before the positive pattern runs.
    """
    assert parse(message).spice == "mild"


@pytest.mark.parametrize(
    "message", ["spicy biryani", "extra spicy", "something hot", "teekha chahiye"]
)
def test_heat_is_read_when_it_is_actually_asked_for(message):
    assert parse(message).spice == "hot"


def test_non_veg_is_not_read_as_veg():
    """"non veg" contains "veg" — the same trap as "not spicy"."""
    assert parse("non veg biryani").veg is False
    assert parse("nonveg").veg is False
    assert parse("non-vegetarian thali").veg is False
    assert parse("veg biryani").veg is True
    assert parse("vegetarian thali").veg is True


def test_filter_words_do_not_survive_as_search_terms():
    """A constraint is consumed, not searched for.

    Left in `terms`, "vegetarian" is sent to the database as a dish name and
    the completeness rule in `_fuzzy_hit` then requires it to match — turning
    a filter into a query that reliably finds nothing.
    """
    craving = parse("spicy vegetarian biryani under 400")
    assert craving.terms == ("biryani",)
    assert (craving.spice, craving.veg, craving.max_price_paise) == (
        "hot",
        True,
        40000,
    )


def test_romanised_hindi_is_ordinary_input_here():
    """This surface answers in the diner's own script by design (README §30)."""
    assert parse("kuch spicy chahiye").spice == "hot"
    assert parse("achha biryani chahiye").terms == ("biryani",)


def test_terms_are_capped_and_keep_the_head_of_the_sentence():
    craving = parse("biryani kebab tikka naan raita salan phirni")
    assert len(craving.terms) == 4
    assert craving.terms[0] == "biryani"


def test_terms_are_deduplicated_but_keep_their_order():
    assert parse("biryani and more biryani, dosa").terms == ("biryani", "dosa")


def test_a_greeting_parses_to_nothing_and_costs_no_query():
    """`is_empty()` is the difference between "don't search" and "found none"."""
    for message in ("hi", "hello there", "", "   ", "ok thanks"):
        assert parse(message).is_empty()


def test_a_craving_with_only_a_constraint_is_not_empty():
    """"Vegetarian dinner for two" has no keyword and is still a real query."""
    assert not parse("Vegetarian dinner for two").is_empty()
    assert not parse("something under 300").is_empty()
    assert Craving().is_empty()


def test_parse_never_raises_on_hostile_input():
    for message in ("%%%", "\\_%", "🍛" * 50, "a" * 5000, "under under under"):
        parse(message)
