"""Request and response models for the menu PDF import.

Shared by both routers — the merchant's own console and the staff console —
because the payloads are identical and only the tenancy differs. See
`app/menu/importer.py` for why that split exists at all.
"""

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field

#: A menu is bigger than a dish photo and smaller than a brochure.
#: `app/core/storage.py` caps images at 5 MB; this is its own number because a
#: 12-page menu legitimately exceeds that.
MAX_PDF_BYTES = 10 * 1024 * 1024


class ImportItemOut(BaseModel):
    """One proposed dish, as the reviewer sees it."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    category_title: str
    name: str
    description: str | None
    # NULL means the extractor could not read a price, and the console must
    # render that as an empty field the reviewer has to fill — never as zero,
    # which is a real price a diner could order at.
    price_paise: int | None
    veg: bool
    spice: str | None
    page: int
    # The line this was read from. The reviewer's evidence, and all that
    # remains of the PDF once extraction finishes.
    source_text: str | None
    decision: str
    sort_order: int


class ImportOut(BaseModel):
    """One import and its proposals.

    NO `from_attributes`, deliberately. `items` shares a name with the lazy
    `MenuImport.items` relationship, and validating from the ORM object would
    reach for it outside an await — a `MissingGreenlet` at response time.
    `app/menu/routes.py:_out` names every field instead.
    """

    id: int
    status: str
    filename: str
    page_count: int
    last_error: str | None
    created_at: datetime
    published_at: datetime | None
    items: list[ImportItemOut] = []


class ImportRow(BaseModel):
    """One line of the import history. No items — the list does not need them."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    status: str
    filename: str
    page_count: int
    last_error: str | None
    created_at: datetime
    published_at: datetime | None


class ImportItemUpdate(BaseModel):
    """A reviewer's edit and verdict, together.

    ONE CALL BECAUSE IT IS ONE GESTURE. A reviewer fixes a price and accepts
    the row in the same motion; splitting it means the accept can succeed after
    the edit failed, and a dish is then published at the price the machine
    guessed rather than the one the human typed.

    Every field is optional and only what was sent is applied — the difference
    between PATCH and PUT, and easy to get wrong in the direction that blanks a
    description somebody wrote.
    """

    category_title: str | None = Field(default=None, min_length=1, max_length=80)
    name: str | None = Field(default=None, min_length=1, max_length=120)
    description: str | None = Field(default=None, max_length=2000)
    # Paise, and `ge=1` rather than `ge=0`: a free dish is not what anybody is
    # trying to express here, and a zero that reached `menu_items` would be an
    # orderable item at no charge.
    price_paise: int | None = Field(default=None, ge=1, le=5_000_000)
    veg: bool | None = None
    spice: str | None = Field(default=None, max_length=16)
    decision: str | None = Field(default=None, pattern="^(pending|accepted|rejected)$")


class BulkDecision(BaseModel):
    """Accept or reject every proposal in one import.

    `accept all` is the common case for a clean extraction, and asking a rep to
    tick sixty rows individually is how a menu ends up half-imported.
    """

    decision: str = Field(pattern="^(pending|accepted|rejected)$")
    # Optional narrowing so "accept everything that has a price" is one call —
    # the rows without one cannot be published anyway.
    only_priced: bool = False


class PublishOut(BaseModel):
    """What publishing created."""

    categories_created: int
    items_created: int
