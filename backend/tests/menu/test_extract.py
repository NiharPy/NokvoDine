"""Price parsing, and what the extractor does with a model's answer.

THE PRICE TABLE IS THE POINT OF THIS FILE. README §5 puts pricing in
deterministic code and nowhere else; `to_paise` is the boundary where a number
a language model produced becomes a number the system will charge somebody, and
every case below that resolves to None is a case where guessing would have
reached a diner as a real order at a real price.
"""

from __future__ import annotations

import pytest

from app.menu.extract import MenuExtractor, to_paise


@pytest.mark.parametrize(
    "given,expected",
    [
        # What Indian menus actually print.
        ("320", 32000),
        ("₹320", 32000),
        ("Rs 320", 32000),
        ("Rs. 320", 32000),
        ("INR 320", 32000),
        ("MRP 320", 32000),
        ("320/-", 32000),
        ("320.00", 32000),
        ("320.50", 32050),
        ("1,250", 125000),
        ("₹ 1,250 /-", 125000),
        ("320 only", 32000),
        ("320 per plate", 32000),
        (320, 32000),
        (320.5, 32050),
    ],
)
def test_prices_a_menu_really_prints(given, expected):
    assert to_paise(given) == expected


@pytest.mark.parametrize(
    "given",
    [
        # A range is two dishes or a portion choice, and picking either end is
        # inventing a price.
        "120-180",
        "120 / 180",
        "half 120 full 180",
        # Not a price at all.
        "320 kcal",
        "serves 2",
        "market price",
        "",
        "   ",
        None,
        True,
        # Outside any sane band — a phone number, a year, a table number.
        "9999999999",
        "1",
        "0",
    ],
)
def test_anything_ambiguous_becomes_none(given):
    """None is a real answer, and the important one.

    A null price forces the reviewer to look at the row. A plausible wrong
    number does not.
    """
    assert to_paise(given) is None


# --------------------------------------------------------- parsing the answer


def test_a_clean_answer_becomes_dishes():
    dishes = MenuExtractor._parse(
        '{"items":[{"name":"Mutton Biryani","category":"Biryani",'
        '"price":"₹320","description":"Slow-cooked","veg":false,'
        '"source":"Mutton Biryani ... 320"}]}',
        page=2,
    )

    assert len(dishes) == 1
    dish = dishes[0]
    assert dish.name == "Mutton Biryani"
    assert dish.category_title == "Biryani"
    assert dish.price_paise == 32000
    assert dish.veg is False
    assert dish.page == 2
    assert dish.source_text == "Mutton Biryani ... 320"


def test_a_fenced_answer_is_still_read():
    """Models add ```json despite being told not to."""
    dishes = MenuExtractor._parse(
        '```json\n{"items":[{"name":"Idli","price":"60"}]}\n```', page=1
    )

    assert [d.name for d in dishes] == ["Idli"]


def test_an_unreadable_price_survives_as_a_null_not_a_guess():
    dishes = MenuExtractor._parse(
        '{"items":[{"name":"Thali","price":"180-260"}]}', page=1
    )

    assert dishes[0].price_paise is None


def test_a_dish_with_no_name_is_not_a_dish():
    dishes = MenuExtractor._parse(
        '{"items":[{"name":"","price":"200"},{"price":"300"}]}', page=1
    )

    assert dishes == []


def test_an_unknown_veg_flag_defaults_to_vegetarian():
    """A reviewer correcting "this is chicken" is a smaller failure than a
    diner being served meat they avoid."""
    dishes = MenuExtractor._parse('{"items":[{"name":"Curry"}]}', page=1)

    assert dishes[0].veg is True


def test_junk_from_the_model_yields_nothing_rather_than_raising():
    """One bad page must not lose the rest of the menu."""
    for answer in ("not json at all", "", "[]", '{"nope": 1}', "null"):
        assert MenuExtractor._parse(answer, page=1) == []


def test_a_runaway_page_is_capped():
    rows = ",".join(f'{{"name":"Dish {n}","price":"120"}}' for n in range(200))
    dishes = MenuExtractor._parse('{"items":[' + rows + "]}", page=1)

    assert len(dishes) == 60
