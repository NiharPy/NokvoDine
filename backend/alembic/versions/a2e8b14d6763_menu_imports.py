"""menu imports

A menu PDF, and the dishes a machine proposed from it.

WHY DRAFT TABLES RATHER THAN WRITING `menu_items` DIRECTLY. README §5 puts
pricing in deterministic code and nowhere else, and a price a language model
read off a PDF is not that. Nothing in these tables is visible to a diner, to
the catalog, or to an order; the only way across that line is a human accepting
a row. These exist to hold the gap between "we read your menu" and "this is
your menu".

`menu_import_items.price_paise` IS NULLABLE ON PURPOSE. Integer paise like
every other price in the schema, but one the extractor could not read
confidently lands NULL rather than as a guess — a null forces the reviewer to
look, and a plausible wrong number does not.

No column holds the PDF. It is read in the request and dropped; the container
in `app/core/storage.py` is public-blob-read (README §14) and a menu PDF
routinely carries the owner's phone number and address. What survives is
`source_text` — the line each dish was read from, which is what a reviewer
needs anyway.

Revision ID: a2e8b14d6763
Revises: 6e8ee5b3c174
Create Date: 2026-08-27

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'a2e8b14d6763'
down_revision: Union[str, Sequence[str], None] = '6e8ee5b3c174'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        "menu_imports",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("restaurant_id", sa.Integer(), nullable=False),
        # VARCHAR, not a native enum: a later state is then a one-line change
        # and no migration. Same choice as `users.role`.
        sa.Column("status", sa.String(length=20), nullable=False,
                  server_default="uploaded"),
        sa.Column("filename", sa.String(length=255), nullable=False),
        sa.Column("page_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("last_error", sa.String(length=500), nullable=True),
        sa.Column("created_by_user_id", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("id"),
        sa.ForeignKeyConstraint(["restaurant_id"], ["restaurants.id"],
                                ondelete="CASCADE"),
        # SET NULL, not CASCADE: the import records what happened to the
        # restaurant, and stays true after the account that did it is gone.
        sa.ForeignKeyConstraint(["created_by_user_id"], ["users.id"],
                                ondelete="SET NULL"),
    )
    op.create_index("ix_menu_imports_restaurant_id", "menu_imports",
                    ["restaurant_id"])
    op.create_index("ix_menu_imports_status", "menu_imports", ["status"])
    # The sweep for interrupted extractions orders by age, and the console
    # lists a restaurant's imports newest first.
    op.create_index("ix_menu_imports_created_at", "menu_imports", ["created_at"])

    op.create_table(
        "menu_import_items",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("import_id", sa.Integer(), nullable=False),
        sa.Column("restaurant_id", sa.Integer(), nullable=False),
        sa.Column("category_title", sa.String(length=80), nullable=False,
                  server_default="Menu"),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        # Nullable — see the module docstring. This is the money rule.
        sa.Column("price_paise", sa.BigInteger(), nullable=True),
        sa.Column("veg", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("spice", sa.String(length=16), nullable=True),
        sa.Column("page", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("source_text", sa.Text(), nullable=True),
        sa.Column("decision", sa.String(length=16), nullable=False,
                  server_default="pending"),
        sa.Column("sort_order", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.ForeignKeyConstraint(["import_id"], ["menu_imports.id"],
                                ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["restaurant_id"], ["restaurants.id"],
                                ondelete="CASCADE"),
    )
    op.create_index("ix_menu_import_items_import_id", "menu_import_items",
                    ["import_id"])
    op.create_index("ix_menu_import_items_restaurant_id", "menu_import_items",
                    ["restaurant_id"])


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index("ix_menu_import_items_restaurant_id",
                  table_name="menu_import_items")
    op.drop_index("ix_menu_import_items_import_id", table_name="menu_import_items")
    op.drop_table("menu_import_items")
    op.drop_index("ix_menu_imports_created_at", table_name="menu_imports")
    op.drop_index("ix_menu_imports_status", table_name="menu_imports")
    op.drop_index("ix_menu_imports_restaurant_id", table_name="menu_imports")
    op.drop_table("menu_imports")
