"""The gate in front of the model, and what comes back through it.

⚠️ THE GATE IS THE COST CONTROL, SO IT IS TESTED LIKE ONE. `handler.py` spent
its opening paragraph arguing the front door should never call a model, and the
answer to that argument is not "we changed our minds" — it is that a bare dish
name still never reaches one. Every assertion below about `needs_model`
returning False is an assertion about the bill on the highest-volume
unauthenticated surface in the product.

⚠️ AND NOTHING HERE TOUCHES THE NETWORK. `understand()` and `narrate()` make
HTTP calls, so what is tested is the gate, the parsing of what a model returns,
and the refusal to trust it — which is all of the logic and none of the vendor.
"""

from __future__ import annotations

import pytest

from app.discovery.query import Craving, parse
from app.platform_bot import understand


def gate(message: str) -> bool:
    """`needs_model`, given the parse the handler would have done."""
    return understand.needs_model(message, parse(message))


# ------------------------------------------------------- what stays free


@pytest.mark.parametrize(
    "message",
    ["biryani", "Dosa", "masala dosa", "chicken biryani", "pizza", "haleem"],
)
def test_a_dish_name_never_reaches_a_model(message):
    """⚠️ THE WHOLE COST ARGUMENT, IN ONE ASSERTION.

    `query.py` is good at exactly this and runs in microseconds. A change that
    makes these True has moved the front door onto a paid path for the most
    common message it receives, and that is a decision to make deliberately
    rather than to discover on an invoice.
    """
    assert gate(message) is False


def test_the_shortcut_rows_all_stay_on_the_free_path():
    """Every row of the follow-up list is fed back through `parse`, so a term
    that tripped the gate would spend a model call on a button tap."""
    from app.platform_bot import copy

    for term, _title in copy.shortcuts("en"):
        assert gate(term) is False, f"{term!r} would cost a model call"


# -------------------------------------------------- what the parser got wrong


def test_a_question_reaches_the_model_even_though_it_parses():
    """⚠️ THE FAILURE THAT WAS CONFIDENT RATHER THAN EMPTY.

    "What's good for a first date?" is not a dish name, and the old code did
    not find it empty — it extracted the term `date` and searched menus for it.
    The "comes back empty, so ask" escape hatch never fired, so the diner got a
    confident, wrong, empty answer.
    """
    craving = parse("whats good for a first date")
    assert not craving.is_empty(), (
        "if this is empty the parser changed and this test proves less than it "
        "did: the point is that it finds something WRONG, not nothing"
    )
    assert understand.needs_model("whats good for a first date", craving) is True


@pytest.mark.parametrize(
    "message",
    [
        "నాకు కారంగా ఏదైనా కావాలి",
        "कुछ चटपटा चाहिए",
        "ఇక్కడ మంచి బిర్యానీ ఎక్కడ దొరుకుతుంది",
    ],
)
def test_indic_script_always_reaches_the_model(message):
    """⚠️ BECAUSE THE DATABASE CANNOT ANSWER IT.

    `fold` does not transliterate, so these survive it intact and reach a LIKE
    query against Latin menu names. Nothing matches, and the diner is told
    "nothing within 5 km of you just yet" — the market blamed for a parser's
    limit. Romanising them is the only way they can reach a menu at all.
    """
    assert gate(message) is True


@pytest.mark.parametrize(
    "message",
    [
        "something light, nothing heavy",
        "anywhere open right now",
        "kuch acha batao paas mein",
        "manchi biryani ekkada dorukutundi",
    ],
)
def test_a_mood_or_a_question_reaches_the_model(message):
    assert gate(message) is True


def test_an_empty_message_costs_nothing():
    """A greeting is not a question. It must not open the wallet."""
    assert understand.needs_model("", Craving()) is False
    assert understand.needs_model("   ", Craving()) is False


# ------------------------------------------------------------ saying hello


@pytest.mark.parametrize(
    "message",
    [
        "hi", "Hi!", "hello", "hey", "HELLO", "yo", "hi there", "hello anna",
        "good morning", "good evening", "start", "menu",
        "namaste", "namaskaram", "salaam",
        "నమస్కారం", "నమస్తే", "नमस्ते", "नमस्कार",
    ],
)
def test_hello_never_reaches_a_model(message):
    """⚠️ THE ONE MESSAGE THE FRONT DOOR MUST GET RIGHT.

    "hi" folds to a single stopword, so it produces an empty craving — which
    the gate read as "the parser found nothing, ask the model". The model
    answered `chat` with a sentence, and the handler sent that sentence as
    plain text: the three buttons were missing from the first message a
    stranger ever receives from this number.

    The reply to hello is fixed, hand-written per register, and carries
    buttons. It costs nothing and varies in nothing.
    """
    assert understand.is_greeting(message) is True
    assert understand.needs_model(message, parse(message)) is False


def test_namaste_is_a_greeting_and_not_a_dish():
    """⚠️ IT IS NOT IN `query.STOPWORDS`, so `parse` read it as a search TERM
    and a diner who said hello in Hindi was answered "*namaste* — good shout,
    share your location and I'll find who does it best near you."

    This asserts the parser still does that — the handler must not depend on
    `parse` having been fixed, because the fix is to answer before it runs.
    """
    assert parse("namaste").terms == ("namaste",), (
        "if this changed, the greeting check is no longer the only thing "
        "standing between hello and a menu search"
    )
    assert understand.is_greeting("namaste") is True


@pytest.mark.parametrize(
    "message",
    [
        "hi what is good near me",
        "hello whats open now",
        "hey can you find biryani",
        "good morning i want something spicy",
    ],
)
def test_a_greeting_with_a_question_after_it_is_a_question(message):
    """⚠️ EVERY WORD HAS TO BE A GREETING, NOT MERELY THE FIRST ONE. A check
    that fired on the opening word would answer the buttons and never read the
    rest of the sentence."""
    assert understand.is_greeting(message) is False
    assert understand.needs_model(message, parse(message)) is True


def test_a_greeting_beside_a_dish_name_is_not_a_greeting():
    """"hello biryani" is an order, not a hello. It stays on the free parser
    path, which is where a dish name belongs."""
    assert understand.is_greeting("hello biryani") is False
    assert parse("hello biryani").terms == ("biryani",)


# ------------------------------------------------ never trusting the answer


def test_indic_terms_are_dropped_even_though_the_prompt_forbids_them():
    """⚠️ VERIFIED, NOT TRUSTED — the rule `app/chat/language.py` already
    applies to replies, applied one layer down to search terms.

    The prompt asks for romanised Latin. Models comply most of the time and not
    always, and a Telugu term that slipped through would reach the database and
    match nothing, which is the exact bug this module exists to fix.
    """
    assert understand._clean_terms(["biryani", "బిర్యానీ", "dosa"]) == (
        "biryani",
        "dosa",
    )


def test_terms_are_capped_folded_and_deduplicated():
    from app.discovery.query import MAX_TERMS

    cleaned = understand._clean_terms(
        ["Biryani", "biryani", "DOSA", "idli", "vada", "upma", "pongal"]
    )
    assert cleaned[:2] == ("biryani", "dosa"), "folded and deduplicated"
    assert len(cleaned) <= MAX_TERMS


@pytest.mark.parametrize("junk", [None, "biryani", 42, {"a": 1}])
def test_terms_that_are_not_a_list_are_no_terms_at_all(junk):
    assert understand._clean_terms(junk) == ()


def test_an_unreadable_kind_falls_back_rather_than_guessing():
    """⚠️ None MEANS "USE THE PARSER", AND THAT IS A KNOWN QUANTITY.

    Guessing `find` from a malformed answer would search on terms nothing
    validated. The parser's answer is worse on a question and correct on a dish
    name, which is strictly better than a guess.
    """
    assert understand._parse_extract('{"kind": "wat", "terms": ["biryani"]}') is None
    assert understand._parse_extract("not json at all") is None
    assert understand._parse_extract('["a", "list"]') is None


def test_a_bare_number_is_not_read_as_a_price_ceiling():
    """The same rule `query._take_price` states: "biryani for 400" could as
    easily mean four hundred people, and a filter invented from an ambiguous
    number silently hides what a diner asked for. Here the model has to have
    decided it was money — so an out-of-range one is dropped rather than
    clamped."""
    assert (
        understand._parse_extract(
            '{"kind": "find", "terms": [], "max_price": 9999999}'
        ).craving.max_price_paise
        is None
    )


def test_rupees_become_paise():
    understood = understand._parse_extract(
        '{"kind": "find", "terms": ["biryani"], "max_price": 400}'
    )
    assert understood.craving.max_price_paise == 40_000


@pytest.mark.parametrize("spice", ["scorching", "", None, 3])
def test_a_spice_value_outside_the_two_is_no_spice_at_all(spice):
    import json

    understood = understand._parse_extract(
        json.dumps({"kind": "find", "terms": [], "spice": spice})
    )
    assert understood.craving.spice is None


def test_only_a_real_boolean_counts_as_a_diet():
    """⚠️ README §26: A CONSTRAINT FILTERS, IT DOES NOT SCORE. `veg=True`
    removes every non-vegetarian kitchen from the answer, so a truthy string
    read as True would silently hide most of the market from somebody who never
    asked for that."""
    import json

    for junk in ["yes", 1, "true", None]:
        understood = understand._parse_extract(
            json.dumps({"kind": "find", "terms": ["dosa"], "veg": junk})
        )
        assert understood.craving.veg is None, junk


def test_prose_only_survives_on_the_kinds_that_have_no_picks():
    """`reply` answers `chat` and `owner`, where there is nothing to retrieve
    and so nothing to narrate afterwards. One call instead of two."""
    chat = understand._parse_extract(
        '{"kind": "chat", "terms": [], "reply": "Hello! I find kitchens."}'
    )
    assert chat.kind == "chat"
    assert chat.reply == "Hello! I find kitchens."


# --------------------------------------------------------------- the facts


def test_the_model_is_shown_only_the_kitchens_that_were_found():
    """⚠️ AN INVENTED KITCHEN IS A `wa.me` LINK TO A BUSINESS THAT WILL NOT
    ANSWER. `app/models/restaurant.py` calls that a correctness requirement
    rather than bookkeeping, so the narration prompt is given a closed list and
    told it may name no others. This asserts the list is what it says it is."""
    from app.platform_bot.recommend import Pick

    facts = understand._facts(
        [
            Pick(
                name="Bawarchi",
                distance_km=1.2,
                open_now=True,
                whatsapp_phone="919000000000",
                cuisine="Hyderabadi",
                matched=("Chicken Biryani",),
            )
        ],
        5.0,
    )

    assert "Bawarchi" in facts
    assert "1.2 km away" in facts
    assert "open now" in facts
    assert "Chicken Biryani" in facts
    # The phone number is a credential the diner already has; it is not a fact
    # the model needs and must not be a fact it can print into prose.
    assert "919000000000" not in facts


def test_an_empty_result_says_so_rather_than_saying_nothing():
    facts = understand._facts([], 5.0)
    assert "none" in facts.lower()
    assert "5 km" in facts.lower()
