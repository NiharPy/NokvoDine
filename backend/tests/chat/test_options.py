"""The trailer filter.

`[[OPTIONS]]` reaching a diner's screen is the only way this feature fails
visibly, so the split-across-deltas cases are enumerated rather than sampled.
"""

from __future__ import annotations

import pytest

from app.chat.options import (
    MAX_LIST_ROWS,
    SENTINEL,
    SENTINEL_ADDRESS,
    OptionsFilter,
    parse,
    payload,
)


def run(chunks: list[str]) -> tuple[str, list[str]]:
    """Feed a reply through the filter; returns visible text and options."""
    text, _, options = run_full(chunks)
    return text, options


def run_full(chunks: list[str]) -> tuple[str, str | None, list[str]]:
    f = OptionsFilter()
    out = "".join(f.feed(c) for c in chunks)
    tail, kind, options = f.finish()
    return out + tail, kind, options


def test_a_reply_with_no_trailer_is_passed_through_untouched():
    text, options = run(["Sure! ", "Here are ", "three picks."])
    assert text == "Sure! Here are three picks."
    assert options == []


def test_the_trailer_is_stripped_and_parsed():
    text, options = run(["Which biryani?\n", SENTINEL, " Chicken | Mutton | Veg"])
    assert text == "Which biryani?"
    assert options == ["Chicken", "Mutton", "Veg"]


@pytest.mark.parametrize("split", range(1, len(SENTINEL)))
def test_a_sentinel_split_across_deltas_never_leaks(split):
    """The whole reason `feed` holds back a tail.

    Streamed token by token, the sentinel arrives in pieces; emitting any
    prefix of it puts literal `[[OPT` on screen. Every split point is checked
    because the off-by-one only shows up at one of them.
    """
    reply = "Pick one.\n"
    head, rest = SENTINEL[:split], SENTINEL[split:]
    text, options = run([reply, head, rest + " Yes | No"])

    assert "[" not in text
    assert "OPTIONS" not in text
    assert text == "Pick one."
    assert options == ["Yes", "No"]


def test_one_character_at_a_time():
    """The pathological case: every delta is a single character."""
    reply = f"Spicy or mild?\n{SENTINEL} Spicy | Mild"
    text, options = run(list(reply))
    assert text == "Spicy or mild?"
    assert options == ["Spicy", "Mild"]


def test_an_empty_trailer_yields_no_options_and_no_leak():
    text, options = run(["All set.\n", SENTINEL, "   "])
    assert text == "All set."
    assert options == []


def test_a_trailer_with_only_separators_yields_nothing():
    text, options = run(["Hmm.\n", SENTINEL, " | | "])
    assert text == "Hmm."
    assert options == []


def test_a_sentinel_mid_answer_keeps_the_prose_before_it():
    """Fail-safe, not fail-pretty: the diner still gets a readable answer."""
    text, options = run(["Here you go. ", SENTINEL, " A | B"])
    assert text == "Here you go."
    assert options == ["A", "B"]


def test_only_the_first_trailer_line_is_read():
    """A model that keeps writing loses the extra text rather than smuggling
    it into a button."""
    text, options = run(["Q?\n", SENTINEL, " A | B\nignore me entirely"])
    assert text == "Q?"
    assert options == ["A", "B"]


def test_duplicates_and_blanks_are_dropped():
    assert parse(" Veg | veg |  | Non-veg ") == ["Veg", "Non-veg"]


def test_more_than_ten_options_are_truncated():
    assert len(parse(" | ".join(str(i) for i in range(20)))) == MAX_LIST_ROWS


def test_three_or_fewer_render_as_buttons_and_more_as_a_list():
    assert payload(["A", "B", "C"])["style"] == "buttons"
    assert payload(["A", "B", "C", "D"])["style"] == "list"
    assert payload([]) is None


def test_titles_are_clipped_to_whatsapp_limits():
    """Kept renderable on WhatsApp by construction — see the module docstring."""
    long = "Yes, please place that order right now"
    button = payload([long])["options"][0]
    row = payload([long, "b", "c", "d"])["options"][0]

    assert len(button) <= 20
    assert button.endswith("…")
    # A list row is allowed to be longer than a button, and is.
    assert 20 < len(row) <= 24


# --------------------------------------------------------------- address form


def test_the_address_sentinel_is_recognised_and_stripped():
    text, kind, options = run_full(
        ["Where should it go?\n", SENTINEL_ADDRESS, ""]
    )
    assert text == "Where should it go?"
    assert kind == "address"
    # An address request carries no payload: the fields are the client's
    # business, and a model choosing them is a model inventing a form.
    assert options == []


@pytest.mark.parametrize("split", range(1, len(SENTINEL_ADDRESS)))
def test_the_address_sentinel_never_leaks_when_split(split):
    head, rest = SENTINEL_ADDRESS[:split], SENTINEL_ADDRESS[split:]
    text, kind, _ = run_full(["Almost there.\n", head, rest])
    assert "[" not in text and "ADDRESS" not in text
    assert text == "Almost there."
    assert kind == "address"


def test_the_earliest_sentinel_wins_when_a_model_emits_both():
    """It keeps the one the model committed to before changing its mind."""
    text, kind, _ = run_full([f"Q?\n{SENTINEL_ADDRESS}\n{SENTINEL} A | B"])
    assert text == "Q?"
    assert kind == "address"


def test_no_sentinel_still_reports_no_kind():
    text, kind, options = run_full(["Just an answer."])
    assert (text, kind, options) == ("Just an answer.", None, [])


# ---------------------------------------------------- markers the model invents

LEAKED = (
    "What's your mood: biryani or kebab/meal?\n"
    "[[Biryani]] Biryani | [[Kebab/Meal]] Kebab/Meal | [[Anything Spicy]] Anything spicy"
)


@pytest.mark.parametrize("split", range(1, len(LEAKED)))
def test_an_invented_marker_never_reaches_the_screen(split):
    """Seen live on 2026-08-21, and it is the failure this module exists to stop.

    The model had the right idea and the wrong sentinel — `[[Biryani]]` instead
    of `[[OPTIONS]]` — so an exact-match filter found nothing to strip and the
    whole line was printed to a diner. Every split point, because the off-by-one
    only shows at one of them.
    """
    trailing = OptionsFilter()
    visible = trailing.feed(LEAKED[:split]) + trailing.feed(LEAKED[split:])
    tail, kind, options = trailing.finish()

    assert "[[" not in visible + tail
    assert (visible + tail) == "What's your mood: biryani or kebab/meal?"
    assert kind == "options"
    # And the buttons the model meant are recovered rather than merely dropped.
    assert options == ["Biryani", "Kebab/Meal", "Anything spicy"]


def test_a_marker_mid_sentence_is_ordinary_text():
    """`[[` is only a trailer at the start of a line.

    A diner asking about wiki syntax, or a model quoting them, must not have
    the rest of the answer swallowed as buttons.
    """
    text = "In wiki syntax [[a link]] means a page reference."

    trailing = OptionsFilter()
    visible = trailing.feed(text)
    tail, kind, options = trailing.finish()

    assert visible + tail == text
    assert kind is None
    assert options == []


def test_an_unclosed_bracket_is_released_rather_than_held_forever():
    """A `[[` that never closes must not hold the answer hostage.

    Held from the bracket, an answer that opens one and never closes it would
    stall and then dump — so the hold is bounded, and beyond that the text is
    ordinary again.
    """
    text = "Here is a thought:\n[[ and then I kept writing for quite a while " + (
        "x" * 120
    )

    trailing = OptionsFilter()
    visible = trailing.feed(text)
    tail, kind, options = trailing.finish()

    assert visible + tail == text
    assert kind is None


def test_the_real_sentinel_still_wins_over_an_invented_one():
    """Ours is checked first, so a reply carrying both keeps the real trailer."""
    text = "Pick one.\n[[OPTIONS]] Chicken | Mutton\n[[Later]] Nope"

    trailing = OptionsFilter()
    trailing.feed(text)
    _, kind, options = trailing.finish()

    assert kind == "options"
    assert options == ["Chicken", "Mutton"]


def test_an_invented_address_marker_is_stripped_as_options_not_a_form():
    """Erring towards options is the safe direction.

    An invented marker becomes an options trailer, which at worst offers no
    buttons. Reading it as an address request would put a form collecting a
    home address on a surface that takes no orders.
    """
    trailing = OptionsFilter()
    trailing.feed("Where to?\n[[ADDRESS PLEASE]] ")
    _, kind, _ = trailing.finish()

    assert kind == "options"
