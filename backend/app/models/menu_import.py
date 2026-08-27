"""A menu PDF, and the dishes a machine proposed from it.

WHY DRAFT TABLES INSTEAD OF WRITING STRAIGHT THROUGH. README §5 puts pricing in
deterministic code and nowhere else, and a price a language model read off a
PDF is not that. So extraction produces a PROPOSAL and nothing more: no row
here is a menu row, nothing here is visible to a diner, to the catalog, or to
an order, and the only way across that line is a human saying yes. These two
tables exist to hold the gap between "we read your menu" and "this is your
menu".

THE PDF ITSELF IS NEVER STORED. It is read in the request, extracted, and
dropped. `app/core/storage.py`'s container is public-blob-read by design
(README §14) because WhatsApp fetches media by URL, and a restaurant's menu PDF
routinely carries the owner's phone number and home address — putting one in a
world-readable container to save re-uploading it is a bad trade. What survives
is `MenuImportItem.source_text`: the line the dish came from, which is what a
reviewer actually needs.

The cost of that choice is honest and small: an extraction interrupted by a
deploy cannot be resumed, only re-uploaded. `status` records that plainly
rather than leaving a row that looks like it is still working.
"""

import enum
from datetime import UTC, datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    DateTime,
    Enum,
    ForeignKey,
    Integer,
    String,
    Text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.db import Base


class ImportStatus(str, enum.Enum):
    """Where one uploaded PDF has got to.

    Deliberately the same shape as `whatsapp_accounts.status`: a durable row
    carrying its own progress, so a reader can always answer "what is happening
    to this?" from the database rather than from a log. `native_enum=False`
    renders it VARCHAR with no CHECK, so a later state is a one-line change and
    no migration.
    """

    #: Accepted, not yet read.
    uploaded = "uploaded"
    #: Being read. A row parked here past the sweep window is a dropped task.
    extracting = "extracting"
    #: Proposals are ready for a human.
    ready = "ready"
    #: The accepted proposals became real menu rows. Terminal.
    published = "published"
    #: Could not be read. `last_error` says why, in words a rep can act on.
    failed = "failed"


class ItemDecision(str, enum.Enum):
    """What the reviewer said about one proposed dish.

    `pending` is the default and the only state that blocks publishing, which
    is the point: a dish nobody looked at must not become a dish a diner can
    order.
    """

    pending = "pending"
    accepted = "accepted"
    rejected = "rejected"


class MenuImport(Base):
    __tablename__ = "menu_imports"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    restaurant_id: Mapped[int] = mapped_column(
        ForeignKey("restaurants.id", ondelete="CASCADE"), index=True
    )

    status: Mapped[ImportStatus] = mapped_column(
        Enum(ImportStatus, name="menu_import_status", native_enum=False),
        default=ImportStatus.uploaded,
        server_default=ImportStatus.uploaded.value,
        nullable=False,
        index=True,
    )

    # What the rep uploaded, for the screen to echo back. Not a path — nothing
    # is stored — just the name, so a reviewer looking at two imports can tell
    # which menu is which.
    filename: Mapped[str] = mapped_column(String(255))
    page_count: Mapped[int] = mapped_column(Integer, default=0)

    # A sentence for a person, not a stack trace. Shown on the console when an
    # import fails, so it has to say what to do next.
    last_error: Mapped[str | None] = mapped_column(String(500))

    # WHO uploaded it — a rep or the owner, and the two have different support
    # stories. SET NULL rather than CASCADE: the import is a record of what
    # happened to the restaurant, and it stays true after an account is gone.
    created_by_user_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC), index=True
    )
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    items: Mapped[list["MenuImportItem"]] = relationship(
        back_populates="parent",
        cascade="all, delete-orphan",
        order_by="MenuImportItem.sort_order",
    )


class MenuImportItem(Base):
    __tablename__ = "menu_import_items"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    import_id: Mapped[int] = mapped_column(
        ForeignKey("menu_imports.id", ondelete="CASCADE"), index=True
    )
    # Denormalised, so tenant scoping never joins through the parent — the same
    # reason `MenuItem.restaurant_id` exists beside `category_id`.
    restaurant_id: Mapped[int] = mapped_column(
        ForeignKey("restaurants.id", ondelete="CASCADE"), index=True
    )

    # A title, not a `MenuCategory` id. Nothing in `menu_categories` exists yet
    # — publishing is what creates them — and pointing at a row that has to be
    # invented later would mean either creating categories for a menu nobody
    # accepted, or a nullable FK that is null for the whole useful life of the
    # row.
    category_title: Mapped[str] = mapped_column(String(80), default="Menu")

    name: Mapped[str] = mapped_column(String(120))
    description: Mapped[str | None] = mapped_column(Text)

    # NULLABLE, AND THAT IS THE FEATURE. Integer paise like everywhere else,
    # but a price the extractor could not read confidently lands here as NULL
    # rather than as a guess. A null forces the reviewer to look at it; a
    # plausible wrong number does not, and that number would reach a diner as a
    # real order at a real price.
    price_paise: Mapped[int | None] = mapped_column(BigInteger)

    veg: Mapped[bool] = mapped_column(Boolean, default=True)
    spice: Mapped[str | None] = mapped_column(String(16))

    page: Mapped[int] = mapped_column(Integer, default=1)

    # The reviewer's evidence: the raw text this dish was read from. It is the
    # difference between "trust the machine" and "check the machine", and it is
    # also all that remains of the PDF once extraction finishes.
    source_text: Mapped[str | None] = mapped_column(Text)

    decision: Mapped[ItemDecision] = mapped_column(
        Enum(ItemDecision, name="menu_import_decision", native_enum=False),
        default=ItemDecision.pending,
        server_default=ItemDecision.pending.value,
        nullable=False,
    )

    sort_order: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC)
    )

    parent: Mapped["MenuImport"] = relationship(back_populates="items")
