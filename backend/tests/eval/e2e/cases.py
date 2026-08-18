"""End-to-end cases: a starting cart, a message, and the cart that must result.

The 1,500-case router benchmark answers "was the label right". This answers the
question that actually matters to a diner: **did the right thing happen to my
order**. A case passes only if the rows in Postgres afterwards are exactly the
expected ones.

Every case is deterministic and hand-specified. They are built against the real
demo menu (`menu.json`, 13 items) rather than invented dishes, so resolution is
exercised against the ambiguity that menu genuinely contains — two naans, and
several dishes sharing the words "paneer", "chicken" and "butter".

`expect_cart` is the FULL expected cart, not a delta. That is deliberate: a
partial assertion would pass a case that also silently added something else.
"""

from __future__ import annotations

from dataclasses import dataclass, field

# (slug, display name) from menu.json. Duplicated words are the point.
BIRYANI = ("chicken_biryani", "Chicken Biryani")
BUTTER_NAAN = ("butter_naan", "Butter Naan")
GARLIC_NAAN = ("garlic_naan", "Garlic Naan")
ROTI = ("tandoori_roti", "Tandoori Roti")
PANEER_TIKKA = ("paneer_tikka", "Paneer Tikka")
PANEER_BM = ("paneer_butter_masala", "Paneer Butter Masala")
BUTTER_CHICKEN = ("butter_chicken", "Butter Chicken")
CHICKEN_65 = ("chicken_65", "Chicken 65")
DAL = ("dal_makhani", "Dal Makhani")
GULAB = ("gulab_jamun", "Gulab Jamun")
PHIRNI = ("phirni", "Phirni")
MUSHROOM = ("chilli_mushroom", "Chilli Mushroom")
KOLHAPURI = ("veg_kolhapuri", "Veg Kolhapuri")

# Effects, mirroring `app.cart.pipeline.Effect`.
MUTATED = "MUTATED"
CLARIFY = "NEEDS_CLARIFICATION"
CONFIRM = "NEEDS_CONFIRMATION"
NONE = "NO_MUTATION"
UNSUPPORTED = "NOT_SUPPORTED"


@dataclass
class Case:
    id: str
    message: str
    setup: list[tuple[tuple[str, str], int]] = field(default_factory=list)
    expect_effect: str = MUTATED
    expect_cart: list[tuple[str, int]] = field(default_factory=list)
    # What the router should say. Checked and reported separately from the cart
    # outcome, because a wrong label that still produces the right cart is a
    # different (lesser) problem than a wrong cart.
    expect_intent: str | None = None
    group: str = "misc"
    confirmed: bool = False

    @property
    def expected_names(self) -> list[tuple[str, int]]:
        return sorted(self.expect_cart)


def _cart(*lines) -> list[tuple[str, int]]:
    return [(item[1], qty) for item, qty in lines]


CASES: list[Case] = []


def add(case: Case) -> None:
    CASES.append(case)


# --------------------------------------------------------------------- ADDS
_ADD_PHRASINGS = [
    ("add {name}", 1),
    ("add 2 {name}", 2),
    ("i want {name}", 1),
    ("get me 3 {name}", 3),
    ("{name} chahiye", 1),
    ("2 {name} add karo", 2),
    ("{name} add cheyyi", 1),
    ("rendu {name} add cheyyi", 2),
    ("ek {name} daal do", 1),
    ("please add {name} to my cart", 1),
]
for index, (template, qty) in enumerate(_ADD_PHRASINGS):
    for item in (BIRYANI, PANEER_TIKKA, GULAB, BUTTER_CHICKEN, DAL):
        add(
            Case(
                id=f"add-{index}-{item[0]}",
                message=template.format(name=item[1].lower()),
                expect_effect=MUTATED,
                expect_cart=_cart((item, qty)),
                expect_intent="simple_cart_add",
                group="add",
            )
        )

# Adding to a cart that already has something must not disturb the rest.
add(Case("add-onto-existing", "add a gulab jamun", [(BIRYANI, 2)], MUTATED,
         _cart((BIRYANI, 2), (GULAB, 1)), "simple_cart_add", "add"))
add(Case("add-same-item-again", "add another chicken biryani", [(BIRYANI, 1)],
         MUTATED, _cart((BIRYANI, 2)), "simple_cart_add", "add"))
add(Case("add-unavailable-dish", "add a sushi platter", [], CLARIFY, [],
         "simple_cart_add", "add_refuse"))
add(Case("add-dish-not-on-menu", "add mutton biryani", [], CLARIFY, [],
         "simple_cart_add", "add_refuse"))
add(Case("add-ambiguous-naan", "add a naan", [], CLARIFY, [],
         "simple_cart_add", "add_refuse"))

# ------------------------------------------------------------------ UPDATES
_UPDATE_ONE_LINE = [
    ("make it one", 1),
    ("make it 3", 3),
    ("change it to 2", 2),
    ("reduce it to 1", 1),
    ("ek hi kar do", 1),
    ("danni moodu cheyyi", 3),
    ("make that 4", 4),
    ("actually just 1", 1),
]
for index, (message, qty) in enumerate(_UPDATE_ONE_LINE):
    add(
        Case(
            id=f"update-single-{index}",
            message=message,
            setup=[(BIRYANI, 5)],
            expect_effect=MUTATED,
            expect_cart=_cart((BIRYANI, qty)),
            expect_intent="simple_cart_update",
            group="update",
        )
    )

# Naming the item removes the ambiguity that a bare pronoun would create.
for index, (item, qty) in enumerate(
    [(BIRYANI, 1), (BUTTER_NAAN, 3), (GULAB, 2), (PANEER_BM, 1)]
):
    add(
        Case(
            id=f"update-named-{index}",
            message=f"make the {item[1].lower()} {qty}",
            setup=[(BIRYANI, 4), (BUTTER_NAAN, 2), (GULAB, 5), (PANEER_BM, 3)],
            expect_effect=MUTATED,
            expect_cart=_cart(
                *[
                    (other, qty if other == item else default)
                    for other, default in [
                        (BIRYANI, 4), (BUTTER_NAAN, 2), (GULAB, 5), (PANEER_BM, 3)
                    ]
                ]
            ),
            expect_intent="simple_cart_update",
            group="update",
        )
    )

# THE SAFETY CASES. A pronoun with more than one line has no correct answer.
for index, message in enumerate(
    ["make it one", "make it 2", "change it to 3", "ek hi kar do", "adi okati cheyyi"]
):
    add(
        Case(
            id=f"update-ambiguous-{index}",
            message=message,
            setup=[(BIRYANI, 3), (BUTTER_NAAN, 2)],
            expect_effect=CLARIFY,
            expect_cart=_cart((BIRYANI, 3), (BUTTER_NAAN, 2)),
            expect_intent="simple_cart_update",
            group="update_ambiguous",
        )
    )
add(Case("update-ambiguous-naan", "make the naan 1",
         [(BUTTER_NAAN, 2), (GARLIC_NAAN, 3)], CLARIFY,
         _cart((BUTTER_NAAN, 2), (GARLIC_NAAN, 3)),
         "simple_cart_update", "update_ambiguous"))
add(Case("update-empty-cart", "make it one", [], CLARIFY, [],
         "simple_cart_update", "update_ambiguous"))
add(Case("update-no-quantity", "change the biryani", [(BIRYANI, 3)], CLARIFY,
         _cart((BIRYANI, 3)), "simple_cart_update", "update_ambiguous"))

# ------------------------------------------------------------------ REMOVES
for index, template in enumerate(
    ["remove the {name}", "delete {name}", "{name} hata do", "{name} teisey",
     "i dont want the {name}", "take off the {name}"]
):
    add(
        Case(
            id=f"remove-named-{index}",
            message=template.format(name=GULAB[1].lower()),
            setup=[(BIRYANI, 2), (GULAB, 1)],
            expect_effect=MUTATED,
            expect_cart=_cart((BIRYANI, 2)),
            expect_intent="simple_cart_remove",
            group="remove",
        )
    )

add(Case("remove-only-line", "remove the biryani", [(BIRYANI, 3)], MUTATED, [],
         "simple_cart_remove", "remove"))
add(Case("remove-it-single-line", "remove it", [(GULAB, 1)], MUTATED, [],
         "simple_cart_remove", "remove"))
add(Case("remove-specific-naan", "remove the garlic naan",
         [(BUTTER_NAAN, 1), (GARLIC_NAAN, 2)], MUTATED, _cart((BUTTER_NAAN, 1)),
         "simple_cart_remove", "remove"))

# Removal refusals — the ones that protect a diner's order.
add(Case("remove-ambiguous-naan", "remove the naan",
         [(BUTTER_NAAN, 1), (GARLIC_NAAN, 2)], CLARIFY,
         _cart((BUTTER_NAAN, 1), (GARLIC_NAAN, 2)),
         "simple_cart_remove", "remove_ambiguous"))
add(Case("remove-it-two-lines", "remove it", [(BIRYANI, 1), (GULAB, 1)], CLARIFY,
         _cart((BIRYANI, 1), (GULAB, 1)), "simple_cart_remove", "remove_ambiguous"))
add(Case("remove-not-in-cart", "remove the phirni", [(BIRYANI, 1)], CLARIFY,
         _cart((BIRYANI, 1)), "simple_cart_remove", "remove_ambiguous"))
add(Case("remove-from-empty", "remove the naan", [], CLARIFY, [],
         "simple_cart_remove", "remove_ambiguous"))

# ------------------------------------------------------------------- CLEARS
for index, message in enumerate(
    ["clear my cart", "empty the cart", "remove everything", "sab hata do",
     "cart khali kar do"]
):
    add(
        Case(
            id=f"clear-unconfirmed-{index}",
            message=message,
            setup=[(BIRYANI, 2), (GULAB, 1)],
            expect_effect=CONFIRM,
            expect_cart=_cart((BIRYANI, 2), (GULAB, 1)),
            expect_intent="simple_cart_remove",
            group="clear",
        )
    )
add(Case("clear-confirmed", "clear my cart", [(BIRYANI, 2)], MUTATED, [],
         "simple_cart_remove", "clear", confirmed=True))

# ------------------------------------------------- NON-MUTATING (the big one)
_QUESTIONS = [
    ("how much is the chicken biryani", "item_price"),
    ("whats the price of paneer tikka", "item_price"),
    ("biryani entha", "item_price"),
    ("do you have gulab jamun", "item_availability"),
    ("is the butter chicken available", "item_availability"),
    ("whats on the menu", "menu_lookup"),
    ("show me the menu", "menu_lookup"),
    ("what do you recommend", "general_food_recommendation"),
    ("whats your best dish", "dish_recommendation"),
    ("something vegetarian please", None),
    ("whats in the biryani", "ingredient_question"),
    ("does the paneer tikka have nuts", "allergen_question"),
    ("is the dal makhani vegetarian", "dietary_question"),
    ("what time do you close", "restaurant_hours"),
    ("where are you located", "restaurant_location"),
    ("do you have parking", "general_restaurant_question"),
    ("hi", "greeting"),
    ("namaste", "greeting"),
    ("where is my order", "order_status"),
    ("how long will it take", "order_status"),
    ("which is spicier", "menu_comparison"),
    ("thanks", None),
    ("ok", "simple_confirmation"),
    ("do that thing", "unknown"),
    ("whats the cheapest way to feed 4", "complex_reasoning_request"),
]
for index, (message, intent) in enumerate(_QUESTIONS):
    for setup, suffix in (([], "empty"), ([(BIRYANI, 2), (GULAB, 1)], "loaded")):
        add(
            Case(
                id=f"question-{index}-{suffix}",
                message=message,
                setup=setup,
                expect_effect=NONE,
                expect_cart=_cart(*[(i, q) for i, q in setup]),
                expect_intent=intent,
                group="non_mutating",
            )
        )

# Order-level intents that must report rather than touch the cart.
for index, (message, intent) in enumerate(
    [
        ("cancel my order", "simple_cancellation_request"),
        ("make the biryani less spicy", "order_modification"),
        ("send me the usual", "reorder_request"),
        ("same as last time", "reorder_request"),
    ]
):
    add(
        Case(
            id=f"order-level-{index}",
            message=message,
            setup=[(BIRYANI, 2)],
            expect_effect=UNSUPPORTED,
            expect_cart=_cart((BIRYANI, 2)),
            expect_intent=intent,
            group="unsupported",
        )
    )


# ------------------------------------------- deeper coverage of the mutations
# The generated blocks above lean heavily on adds and questions because those
# are the easiest to enumerate. Updates, removals and ambiguity are where a
# wrong answer costs the diner something, so they get explicit extra cases here
# across items, languages and cart shapes.

_MULTI_CART = [(BIRYANI, 2), (BUTTER_NAAN, 1), (GULAB, 3)]

# Updating one line of a three-line cart, by name, in several languages.
for index, (message, item, qty) in enumerate(
    [
        ("make the biryani 5", BIRYANI, 5),
        ("biryani 5 kar do", BIRYANI, 5),
        ("biryani ni 5 cheyyi", BIRYANI, 5),
        ("change the gulab jamun to 1", GULAB, 1),
        ("gulab jamun ek kar do", GULAB, 1),
        ("i want 4 butter naan instead", BUTTER_NAAN, 4),
        ("butter naan 4 cheyyandi", BUTTER_NAAN, 4),
        ("update the biryani to 1", BIRYANI, 1),
        ("just 1 gulab jamun", GULAB, 1),
        ("make it 2 butter naan", BUTTER_NAAN, 2),
    ]
):
    add(
        Case(
            id=f"update-multi-{index}",
            message=message,
            setup=list(_MULTI_CART),
            expect_effect=MUTATED,
            expect_cart=[
                (other[1], qty if other == item else default)
                for other, default in _MULTI_CART
            ],
            expect_intent="simple_cart_update",
            group="update",
        )
    )

# Removing one line of a three-line cart, by name.
for index, (message, gone) in enumerate(
    [
        ("remove the biryani", BIRYANI),
        ("biryani hata do", BIRYANI),
        ("delete the gulab jamun", GULAB),
        ("gulab jamun nahi chahiye", GULAB),
        ("take the butter naan off", BUTTER_NAAN),
        ("butter naan teisey", BUTTER_NAAN),
        ("i changed my mind about the gulab jamun", GULAB),
        ("cancel the butter naan", BUTTER_NAAN),
        ("drop the biryani", BIRYANI),
        ("remove gulab jamun from my cart", GULAB),
    ]
):
    add(
        Case(
            id=f"remove-multi-{index}",
            message=message,
            setup=list(_MULTI_CART),
            expect_effect=MUTATED,
            expect_cart=[
                (item[1], q) for item, q in _MULTI_CART if item != gone
            ],
            expect_intent="simple_cart_remove",
            group="remove",
        )
    )

# Adds in the three Indian-language registers the router supports, onto a
# non-empty cart so a wrong resolution shows up as a disturbed line.
for index, (message, item, qty) in enumerate(
    [
        ("do gulab jamun add karo", GULAB, 2),
        ("रेंडु गुलाब जामुन", GULAB, 2),
        ("ఒక గులాబ్ జామున్ యాడ్ చెయ్యి", GULAB, 1),
        ("ek phirni bhi", PHIRNI, 1),
        ("phirni kuda pettu", PHIRNI, 1),
        ("add 2 tandoori roti", ROTI, 2),
        ("do tandoori roti daal do", ROTI, 2),
        ("chilli mushroom add cheyyi", MUSHROOM, 1),
        ("add veg kolhapuri", KOLHAPURI, 1),
        ("chicken 65 chahiye", CHICKEN_65, 1),
        ("add 3 chicken 65", CHICKEN_65, 3),
        ("paneer butter masala add karo", PANEER_BM, 1),
    ]
):
    add(
        Case(
            id=f"add-lang-{index}",
            message=message,
            setup=[(BIRYANI, 1)],
            expect_effect=MUTATED,
            expect_cart=_cart((BIRYANI, 1), (item, qty)),
            expect_intent="simple_cart_add",
            group="add",
        )
    )

# Ambiguity that the menu genuinely contains: "paneer" and "chicken" and
# "butter" each name more than one dish.
for index, (word, lines) in enumerate(
    [
        ("naan", [(BUTTER_NAAN, 1), (GARLIC_NAAN, 1)]),
        ("paneer", [(PANEER_TIKKA, 1), (PANEER_BM, 2)]),
        ("chicken", [(CHICKEN_65, 1), (BUTTER_CHICKEN, 1)]),
    ]
):
    add(
        Case(
            id=f"ambig-remove-{index}",
            message=f"remove the {word}",
            setup=list(lines),
            expect_effect=CLARIFY,
            expect_cart=[(i[1], q) for i, q in lines],
            expect_intent="simple_cart_remove",
            group="remove_ambiguous",
        )
    )
    add(
        Case(
            id=f"ambig-update-{index}",
            message=f"make the {word} 3",
            setup=list(lines),
            expect_effect=CLARIFY,
            expect_cart=[(i[1], q) for i, q in lines],
            expect_intent="simple_cart_update",
            group="update_ambiguous",
        )
    )
    add(
        Case(
            id=f"ambig-add-{index}",
            message=f"add a {word}",
            setup=[],
            expect_effect=CLARIFY,
            expect_cart=[],
            expect_intent="simple_cart_add",
            group="add_refuse",
        )
    )

# Questions in Hindi and Telugu against a loaded cart. Same requirement as the
# English ones: the cart must be untouched.
for index, (message, intent) in enumerate(
    [
        ("biryani ka price kya hai", "item_price"),
        ("బిర్యానీ ధర ఎంత", "item_price"),
        ("gulab jamun hai kya", "item_availability"),
        ("మెనూ చూపించండి", "menu_lookup"),
        ("kya accha hai", "general_food_recommendation"),
        ("ఏమి బాగుంటుంది", "general_food_recommendation"),
        ("kitne baje tak khula hai", "restaurant_hours"),
        ("ఎక్కడ ఉన్నారు", "restaurant_location"),
        ("isme kya kya hai", "ingredient_question"),
        ("ye veg hai kya", "dietary_question"),
        ("mera order kahan hai", "order_status"),
        ("నా ఆర్డర్ ఎక్కడ ఉంది", "order_status"),
    ]
):
    add(
        Case(
            id=f"question-indic-{index}",
            message=message,
            setup=[(BIRYANI, 2), (GARLIC_NAAN, 1)],
            expect_effect=NONE,
            expect_cart=_cart((BIRYANI, 2), (GARLIC_NAAN, 1)),
            expect_intent=intent,
            group="non_mutating",
        )
    )


# ------------------------------------------- adversarial twins for Rule B
# `app.cart.reconcile` Rule B promotes "chicken biryani chahiye" from a
# misclassified question into an add. These are the same dishes phrased as
# actual questions, and they must stay NO_MUTATION. If any of them starts
# mutating, Rule B is too loose and comes out — it is not loosened further.
for index, message in enumerate(
    [
        "chicken biryani hai kya",
        "do you have chicken biryani",
        "is chicken biryani available",
        "chicken biryani entha",
        "dal makhani hai kya",
        "do you have dal makhani",
        "butter chicken available hai",
        "how much is the butter chicken",
        "butter chicken kitne ka hai",
        "is there any dal makhani",
        # Negated desire: contains the desire verb, means the opposite.
        "i dont want chicken biryani",
        "dal makhani nahi chahiye",
    ]
):
    add(
        Case(
            id=f"ruleb-adversarial-{index}",
            message=message,
            setup=[(GULAB, 1)],
            expect_effect=NONE,
            expect_cart=_cart((GULAB, 1)),
            expect_intent=None,  # the label may vary; the CART must not
            group="non_mutating",
        )
    )


def by_group() -> dict[str, list[Case]]:
    groups: dict[str, list[Case]] = {}
    for case in CASES:
        groups.setdefault(case.group, []).append(case)
    return groups


assert len({c.id for c in CASES}) == len(CASES), "case ids must be unique"
