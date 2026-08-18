"""Menu request/response models.

Money crosses this boundary as integer paise only. The API never emits a
formatted currency string — that is the frontend's job, so there is exactly one
formatter to keep correct.
"""

from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

SPICE_LEVELS = ("none", "mild", "medium", "hot")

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
    ingredients: list[str] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)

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
    ingredients: list[str] | None = None
    tags: list[str] | None = None

    @field_validator("ingredients")
    @classmethod
    def _ingredients(cls, v: list[str] | None) -> list[str] | None:
        return _clean_labels(v, MAX_INGREDIENTS)

    @field_validator("tags")
    @classmethod
    def _tags(cls, v: list[str] | None) -> list[str] | None:
        return _clean_labels(v, MAX_TAGS)
