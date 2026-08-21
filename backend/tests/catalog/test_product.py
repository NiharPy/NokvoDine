"""The menu-item → Meta product mapping.

The price tests carry the weight. Everything else here is field plumbing that
would fail loudly; a price built through a float would fail quietly, and the
symptom is a diner charged the wrong amount.
"""

from __future__ import annotations

import pytest

from app.catalog import product as P
from app.core.money import rupees


def test_price_is_built_from_integers_not_floats():
    assert P.price_string(45075) == "450.75 INR"
    assert P.price_string(45000) == "450.00 INR"
    assert P.price_string(32000) == "320.00 INR"
    assert P.price_string(5) == "0.05 INR"
    assert P.price_string(0) == "0.00 INR"


@pytest.mark.parametrize(
    "paise",
    # Awkward magnitudes: single paise, exact rupees, values whose float
    # quotient is inexact, and one past 2**53 where a float cannot represent
    # the paise count at all.
    [1, 7, 70, 105, 199, 1999, 100070, 10000070, 999999999, 2**53 + 75],
)
def test_price_never_drifts_from_the_rupee_formatter(paise):
    """The catalog and the chat must quote the same number for the same dish.

    `rupees()` is what the bot says and what the console shows. If these two
    disagree, a diner is shown one price in the catalog and another in the
    conversation — and the second one is what they are charged.
    """
    amount, currency = P.price_string(paise).split(" ")
    assert currency == P.CURRENCY
    # `rupees()` strips a zero fraction and adds thousands separators; strip
    # both back out to compare the actual quantity.
    assert amount.rstrip("0").rstrip(".") == (
        rupees(paise).lstrip("₹").replace(",", "").rstrip("0").rstrip(".")
    )


def test_integer_arithmetic_holds_where_float_division_stops_being_exact():
    """Why `divmod`, stated honestly.

    Being accurate about this: for integer paise below 2**53, `paise / 100`
    formatted with `:.2f` DOES produce the right string. There is no dramatic
    counter-example at menu prices, and inventing one would be a test that
    teaches something false.

    The reason for integer arithmetic is that README §5 makes it an invariant,
    and an invariant that holds "except where the wire format has a decimal
    point" is not one. Past 2**53 a float cannot represent the paise count at
    all; `divmod` never had a range where it stopped working.
    """
    assert P.price_string(10000070) == "100000.70 INR"

    # 2**53 + 75 = 9007199254741067 paise. The float cannot hold it...
    huge = 2**53 + 75
    assert int(float(huge)) != huge
    # ...and the integer path is still exact: 90071992547410 rupees, 67 paise.
    assert P.price_string(huge) == "90071992547410.67 INR"


async def test_maps_every_field_meta_requires(make_item, restaurant):
    item = await make_item("chicken_biryani", "Chicken Biryani", 32000)
    mapped = P.to_product(item, restaurant)

    assert mapped["id"] == "chicken_biryani"
    assert mapped["title"] == "Chicken Biryani"
    assert mapped["description"] == "Slow-cooked in a sealed handi"
    assert mapped["price"] == "320.00 INR"
    assert mapped["availability"] == "in stock"
    assert mapped["condition"] == "new"
    assert mapped["brand"] == "Spice Route Kitchen"
    assert mapped["link"] == "https://nokvo.test/dine?r=spice_route&i=chicken_biryani"
    assert mapped["image_link"].endswith("chicken_biryani.jpg")

    # Meta rejects a PRODUCT_ITEM missing any of these outright.
    for required in (
        "id", "title", "description", "price",
        "availability", "condition", "brand", "link", "image_link",
    ):
        assert mapped.get(required), required


async def test_unavailable_maps_to_out_of_stock(make_item, restaurant):
    """Sold out must reach the catalog, or a diner orders what the kitchen
    cannot cook — the catalog is browsed without ever asking the bot."""
    item = await make_item("gulab_jamun", "Gulab Jamun", 9000, available=False)
    assert P.to_product(item, restaurant)["availability"] == "out of stock"


async def test_null_description_falls_back_to_the_name(make_item, restaurant):
    """Required by Meta, and null on plenty of real dishes.

    Repeating the name is honest; inventing a description is not.
    """
    item = await make_item("coke", "Coke", 4000, description=None)
    assert P.to_product(item, restaurant)["description"] == "Coke"


async def test_long_fields_are_clipped_to_metas_limits(make_item, restaurant):
    item = await make_item(
        "long", "Chicken Biryani " * 20, 32000, description="very tasty " * 900
    )
    mapped = P.to_product(item, restaurant)
    # `<=`, not `==`: `clip()` rstrips before appending the ellipsis, so a
    # value cut at a space lands one short. Under the limit is the property
    # that matters — Meta rejects the whole payload for one over-long field.
    assert len(mapped["title"]) <= P.TITLE
    assert len(mapped["description"]) <= P.DESCRIPTION
    assert mapped["title"].endswith("…") and mapped["description"].endswith("…")


async def test_an_item_without_a_photo_is_excluded(make_item, restaurant):
    """Meta requires `image_link`. Excluded, never defaulted."""
    item = await make_item("butter_naan", "Butter Naan", 6000, image=False)
    assert P.excluded_reason(item) == "no_image"

    with_photo = await make_item("naan", "Naan", 6000)
    assert P.excluded_reason(with_photo) is None


async def test_hash_changes_with_content_and_not_otherwise(make_item, restaurant):
    """The hash is what keeps sync inside 100 calls/hour."""
    item = await make_item("paneer_tikka", "Paneer Tikka", 28000)
    first = P.content_hash(P.to_product(item, restaurant))

    assert P.content_hash(P.to_product(item, restaurant)) == first

    item.price_paise = 30000
    assert P.content_hash(P.to_product(item, restaurant)) != first


async def test_hash_is_stable_across_key_order(make_item, restaurant):
    item = await make_item("dal", "Dal Tadka", 18000)
    mapped = P.to_product(item, restaurant)
    reordered = dict(reversed(list(mapped.items())))
    assert P.content_hash(mapped) == P.content_hash(reordered)
