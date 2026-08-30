"""Menu request/response models.

Money crosses this boundary as integer paise only. The API never emits a
formatted currency string — that is the frontend's job, so there is exactly one
formatter to keep correct.
"""

from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

SPICE_LEVELS = ("none", "mild", "medium", "hot")

# Bounds on a dish's customization groups. Imported from the model rather
# than restated: they are also WhatsApp payload caps, because every group
# travels in the Flow send payload as its own fixed slot.
from app.models.menu_option import MAX_GROUPS, MAX_OPTIONS  # noqa: E402

MAX_INGREDIENTS = 50
MAX_TAGS = 12
MAX_LABEL_LEN = 32


def _clean_labels(values: list[str] | None, limit: int) -> list[str] | None:
    """Trim, lowercase, drop blanks, de-duplicate, preserve order.

    Lowercasing is what stops "Spicy", "spicy" and "SPICY" becoming three
    different tags that never group together.
    """
    if values is None:
        return None

    seen: set[str] = set()
    out: list[str] = []
    for raw in values:
        label = " ".join(raw.split()).lower()[:MAX_LABEL_LEN]
        if label and label not in seen:
            seen.add(label)
            out.append(label)
    return out[:limit]


class MenuOptionIn(BaseModel):
    """One answer a diner may choose, and what choosing it costs."""

    name: str = Field(min_length=1, max_length=80)

    # SIGNED, so "small, −₹30" is expressible. Bounded well below the item price
    # ceiling: an add-on worth more than ₹10,000 is a typo, and a typo here
    # charges somebody.
    price_delta_paise: int = Field(default=0, ge=-1_000_000, le=1_000_000)
    available: bool = True
    is_default: bool = False


class MenuOptionGroupIn(BaseModel):
    """One question asked about a dish.

    NO `id` FIELD, DELIBERATELY. The route replaces a dish's groups wholesale,
    so an incoming id could only ever name a row about to be deleted — or, if
    trusted, a row belonging to somebody else. Ids go out on `MenuOptionGroupOut`
    and come back from a diner's flow submission; they do not come back from the
    console.
    """

    title: str = Field(min_length=1, max_length=80)

    # `min_select >= 1` IS "required" — see `app/models/menu_option.py`. There is
    # no separate flag, because two fields that must agree drift apart.
    min_select: int = Field(default=0, ge=0, le=MAX_OPTIONS)
    max_select: int = Field(default=1, ge=1, le=MAX_OPTIONS)
    options: list[MenuOptionIn] = Field(default_factory=list)

    @model_validator(mode="after")
    def _coherent(self) -> "MenuOptionGroupIn":
        """A group that cannot be satisfied would block its dish forever.

        Checked here as well as by `ck_option_group_bounds` because a 422 that
        names the problem is worth more to whoever is typing than an
        IntegrityError, and because the option count is not something the
        database constraint can see.
        """
        if self.min_select > self.max_select:
            raise ValueError("min_select cannot exceed max_select")
        if not self.options:
            raise ValueError("a group needs at least one option")
        if len(self.options) > MAX_OPTIONS:
            raise ValueError(f"at most {MAX_OPTIONS} options per group")
        if self.min_select > len(self.options):
            raise ValueError(
                "min_select is higher than the number of options, so this "
                "group could never be answered"
            )
        names = [" ".join(o.name.split()).casefold() for o in self.options]
        if len(names) != len(set(names)):
            raise ValueError("two options in a group cannot share a name")
        return self


class MenuOptionOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    price_delta_paise: int
    available: bool
    is_default: bool
    sort_order: int


class MenuOptionGroupOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    title: str
    min_select: int
    max_select: int
    sort_order: int
    options: list[MenuOptionOut]


class MenuItemOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    category_id: int
    name: str
    price_paise: int
    description: str | None
    veg: bool
    spice: str | None
    popular: bool
    available: bool
    customizable: list[str]
    option_groups: list[MenuOptionGroupOut] = Field(default_factory=list)
    sort_order: int

    image_url: str | None
    calories: int | None
    protein_g: Decimal | None
    carbs_g: Decimal | None
    fat_g: Decimal | None
    ingredients: list[str]
    tags: list[str]


class MenuCategoryOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    slug: str
    title: str
    sort_order: int
    items: list[MenuItemOut]


class MenuCategoryCreate(BaseModel):
    title: str = Field(min_length=1, max_length=80)


class MenuCategoryUpdate(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=80)


class CategoryMove(BaseModel):
    direction: Literal["up", "down"]


class _NutritionFields(BaseModel):
    """Shared bounds. Nulls mean 'not known', which is the common case."""

    calories: int | None = Field(default=None, ge=0, le=20_000)
    protein_g: Decimal | None = Field(default=None, ge=0, le=2000, decimal_places=1)
    carbs_g: Decimal | None = Field(default=None, ge=0, le=2000, decimal_places=1)
    fat_g: Decimal | None = Field(default=None, ge=0, le=2000, decimal_places=1)


class MenuItemCreate(_NutritionFields):
    category_id: int
    name: str = Field(min_length=1, max_length=120)
    # ge=0 not gt=0: a free item is legitimate, a negative price is not.
    price_paise: int = Field(ge=0, le=10_000_000)
    description: str | None = Field(default=None, max_length=500)
    veg: bool = True
    spice: str | None = None
    popular: bool = False
    available: bool = True
    customizable: list[str] = Field(default_factory=list)
    option_groups: list[MenuOptionGroupIn] = Field(default_factory=list)
    ingredients: list[str] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)


    @field_validator("option_groups")
    @classmethod
    def _groups(cls, v):
        """At most `MAX_GROUPS`, and no two asking the same question.

        The cap is a WhatsApp payload cap as much as a sanity one: every group
        travels in the Flow send payload as its own fixed slot, because Flow
        JSON has no repeater.
        """
        if v is None:
            return None
        if len(v) > MAX_GROUPS:
            raise ValueError(f"at most {MAX_GROUPS} option groups per item")
        titles = [" ".join(g.title.split()).casefold() for g in v]
        if len(titles) != len(set(titles)):
            raise ValueError("two groups on one item cannot share a title")
        return v

    @field_validator("ingredients")
    @classmethod
    def _ingredients(cls, v: list[str]) -> list[str]:
        return _clean_labels(v, MAX_INGREDIENTS) or []

    @field_validator("tags")
    @classmethod
    def _tags(cls, v: list[str]) -> list[str]:
        return _clean_labels(v, MAX_TAGS) or []


class MenuItemUpdate(_NutritionFields):
    """All optional — PATCH semantics. Unset fields are left alone.

    Note the difference between *unset* and *null*: omitting `calories` keeps
    the stored value, sending `null` clears it. Routes use
    `model_dump(exclude_unset=True)` so both work.
    """

    # Moving the item to another section. Ownership-checked in the route.
    category_id: int | None = None
    name: str | None = Field(default=None, min_length=1, max_length=120)
    price_paise: int | None = Field(default=None, ge=0, le=10_000_000)
    description: str | None = Field(default=None, max_length=500)
    veg: bool | None = None
    spice: str | None = None
    popular: bool | None = None
    available: bool | None = None
    customizable: list[str] | None = None
    # REPLACED WHOLE, not merged. The console holds the entire group list in
    # local state and sends it back on save, so a partial update has no
    # meaning here — and a merge would need a rule for a group the payload
    # omits, which is exactly the ambiguity `exclude_unset` exists to avoid.
    # Unset leaves the groups alone; `[]` deletes them all.
    option_groups: list[MenuOptionGroupIn] | None = None
    ingredients: list[str] | None = None
    tags: list[str] | None = None


    @field_validator("option_groups")
    @classmethod
    def _groups(cls, v):
        """At most `MAX_GROUPS`, and no two asking the same question.

        The cap is a WhatsApp payload cap as much as a sanity one: every group
        travels in the Flow send payload as its own fixed slot, because Flow
        JSON has no repeater.
        """
        if v is None:
            return None
        if len(v) > MAX_GROUPS:
            raise ValueError(f"at most {MAX_GROUPS} option groups per item")
        titles = [" ".join(g.title.split()).casefold() for g in v]
        if len(titles) != len(set(titles)):
            raise ValueError("two groups on one item cannot share a title")
        return v

    @field_validator("ingredients")
    @classmethod
    def _ingredients(cls, v: list[str] | None) -> list[str] | None:
        return _clean_labels(v, MAX_INGREDIENTS)

    @field_validator("tags")
    @classmethod
    def _tags(cls, v: list[str] | None) -> list[str] | None:
        return _clean_labels(v, MAX_TAGS)
