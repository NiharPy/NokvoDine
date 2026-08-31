"""A menu pasted as JSON.

⚠️ PRICES ARE IN RUPEES HERE AND PAISE EVERYWHERE ELSE, AND THAT IS THE ONE
THING MOST LIKELY TO GO WRONG. §5's rule is that money is integer paise and
never floats, and every column, schema and API in this codebase obeys it. This
one boundary does not, for a reason: a human is typing this by hand, from a menu
card that says ₹380. Asking them for `38000` produces a menu of ₹380 dishes
priced at ₹380 exactly as often as it produces one priced at ₹3.80, and the
mistake is silent either way.

So the field is named `price`, documented as rupees, converted once, and
`MAX_PRICE_RUPEES` refuses the paise-shaped paste explicitly — a dish over
₹10,000 is not a menu, it is somebody who read the rest of the codebase.

⚠️ AND `tags` / `ingredients` ARE NOT DECORATION. `app/taste/mapper.py` maps a
dish onto the taste vocabulary almost entirely from those two columns plus
`veg` and `spice` — README §26 says the seed data supplies "the attribute,
ingredient, diet and spice families almost entirely". A JSON import that dropped
them would create dishes the knowledge graph cannot see, which is a silent hole
in everything built on it.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.schemas.menu import SPICE_LEVELS

#: The most a single dish may cost, in rupees.
#:
#: ⚠️ THIS EXISTS TO CATCH ONE SPECIFIC MISTAKE: paise pasted into a rupee
#: field. `"price": 38000` meaning ₹380 is the obvious slip for anybody who has
#: seen `price_paise` elsewhere in this codebase, and without a bound it produces
#: a ₹38,000 biryani that a diner is eventually quoted. Ten thousand rupees is
#: comfortably above any real dish and far below any plausible paise value.
MAX_PRICE_RUPEES = 10_000

#: What a paste may contain in one go. Not a technical limit — a sanity one: a
#: menu with more dishes than this is a data dump, and importing it silently is
#: worse than refusing it.
MAX_ITEMS = 500


class MenuItemJSON(BaseModel):
    """One dish, as somebody would type it."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=120)

    #: ⚠️ RUPEES. See the module docstring.
    price: float = Field(ge=0, le=MAX_PRICE_RUPEES)

    #: Matched to an existing category by title, case-insensitively, and created
    #: if there is none — the same rule the PDF importer already follows, so two
    #: imports of one menu do not produce "Starters" beside "starters".
    category: str = Field(default="Menu", min_length=1, max_length=80)

    description: str | None = Field(default=None, max_length=500)
    veg: bool = True
    spice: str | None = None

    #: The two the taste graph reads. See the module docstring.
    tags: list[str] = Field(default_factory=list)
    ingredients: list[str] = Field(default_factory=list)

    available: bool = True
    popular: bool = False

    calories: int | None = Field(default=None, ge=0, le=10_000)
    protein_g: float | None = Field(default=None, ge=0, le=1_000)
    carbs_g: float | None = Field(default=None, ge=0, le=1_000)
    fat_g: float | None = Field(default=None, ge=0, le=1_000)

    @field_validator("spice")
    @classmethod
    def _spice(cls, value: str | None) -> str | None:
        """One of the four, or nothing.

        ⚠️ REFUSED RATHER THAN COERCED. `spice` is not free text — it is read by
        the cart, the composer and `app/taste/mapper.py`, which maps it straight
        onto a `spice_level` node. A "very hot" that silently became `None`
        would drop the dish out of every spice-aware path with nothing to show
        for it.
        """
        if value is None:
            return None
        cleaned = value.strip().lower()
        if not cleaned:
            return None
        if cleaned not in SPICE_LEVELS:
            raise ValueError(
                f"must be one of {', '.join(SPICE_LEVELS)} — got {value!r}"
            )
        return cleaned

    @field_validator("tags", "ingredients")
    @classmethod
    def _list(cls, value: list[str]) -> list[str]:
        """Trimmed, de-duplicated, bounded, and order preserved."""
        seen: list[str] = []
        for entry in value:
            cleaned = " ".join(str(entry).split())[:40]
            if cleaned and cleaned.lower() not in {s.lower() for s in seen}:
                seen.append(cleaned)
        return seen[:20]

    @field_validator("name", "category")
    @classmethod
    def _text(cls, value: str) -> str:
        cleaned = " ".join(value.split())
        if not cleaned:
            raise ValueError("must not be blank")
        return cleaned

    @property
    def price_paise(self) -> int:
        """⚠️ ROUNDED ONCE, HERE, AND NEVER RE-DERIVED.

        `round()` rather than `int()`: `int(3.7 * 100)` is 369 on a float, and a
        dish priced a paisa under what the restaurant typed is the kind of error
        nobody finds and everybody argues about.
        """
        return int(round(self.price * 100))


class MenuJSONIn(BaseModel):
    """What the paste box sends.

    Accepts either a bare array or `{"items": [...]}` — both are what people
    actually paste, and refusing one of them is a papercut with no upside.
    The route normalises before it gets here.
    """

    items: list[MenuItemJSON] = Field(min_length=1, max_length=MAX_ITEMS)


class SkippedOut(BaseModel):
    name: str
    reason: str


class MenuJSONResult(BaseModel):
    """What the paste did, in the words the console shows."""

    added: int
    skipped: int
    categories_created: int
    #: Named, not just counted. "3 skipped" is a number somebody has to go and
    #: investigate; "Chicken Biryani — already on the menu" is an answer.
    skipped_items: list[SkippedOut] = Field(default_factory=list)
    #: Whether the taste graph was re-mapped afterwards, and why not if not.
    taste_mapped: bool = False
