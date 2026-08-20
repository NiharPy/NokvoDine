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
