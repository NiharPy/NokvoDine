"""GST identity on restaurants, HSN on dishes, and the invoice series

Revision ID: b6f1e83c07d4
Revises: a3d6e02f71b8
Create Date: 2026-09-01

HAND-WRITTEN, like every migration here — README §56 records why
`--autogenerate` is unusable in this repo.

⚠️ `uq_invoice_series` IS THE POINT OF THE WHOLE REVISION. Rule 46(b) requires a
consecutive serial number, unique per financial year per supplier, and a gap in
that series is a defect somebody has to explain to an assessing officer. The
application allocates `max + 1`, which two concurrent completions will read
identically — this constraint is what makes the second one LOSE and retry
instead of writing a duplicate. Without it the invariant is a comment.

⚠️ EVERY NEW COLUMN ON AN EXISTING TABLE IS NULLABLE OR HAS A SERVER DEFAULT.
`restaurants` and `menu_items` both have live rows, and a restaurant without a
GSTIN keeps taking orders — it just gets order receipts rather than tax
invoices, which is `app/invoicing/service.py`'s deliberate behaviour, not a
degraded one.

`sac_code` carries a server default of 996331 ("services provided by
restaurants, cafes and similar eating facilities") because it is right for
essentially every kitchen on the platform, and a null there would make the
common case the one needing configuration.
"""

from collections.abc import Sequence
from typing import Union

import sqlalchemy as sa
from alembic import op

revision: str = "b6f1e83c07d4"
down_revision: Union[str, Sequence[str], None] = "a3d6e02f71b8"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("restaurants", sa.Column("gstin", sa.String(15), nullable=True))
    op.add_column(
        "restaurants", sa.Column("legal_name", sa.String(160), nullable=True)
    )
    op.add_column(
        "restaurants", sa.Column("registered_address", sa.String(400), nullable=True)
    )
    op.add_column(
        "restaurants", sa.Column("state_code", sa.String(2), nullable=True)
    )
    op.add_column(
        "restaurants",
        sa.Column(
            "sac_code", sa.String(8), nullable=False, server_default="996331"
        ),
    )
    op.add_column("menu_items", sa.Column("hsn_code", sa.String(8), nullable=True))

    op.create_table(
        "invoices",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column(
            "restaurant_id",
            sa.Integer,
            sa.ForeignKey("restaurants.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "order_id",
            sa.Integer,
            sa.ForeignKey("orders.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("number", sa.Integer, nullable=False),
        sa.Column("financial_year", sa.String(7), nullable=False),
        sa.Column("issued_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("supplied_at", sa.DateTime(timezone=True), nullable=False),
        # The supplier, frozen. See `app/models/invoice.py` on why none of this
        # is a join to `restaurants`.
        sa.Column("supplier_legal_name", sa.String(160), nullable=False),
        sa.Column("supplier_trade_name", sa.String(120), nullable=False),
        sa.Column("supplier_address", sa.String(400), nullable=False),
        sa.Column("supplier_gstin", sa.String(15), nullable=False),
        sa.Column("supplier_state_code", sa.String(2), nullable=False),
        sa.Column("recipient_name", sa.String(120), nullable=True),
        sa.Column("recipient_address", sa.String(400), nullable=True),
        # Paise, like every amount in this system (README §5).
        sa.Column("taxable_paise", sa.BigInteger, nullable=False),
        sa.Column("cgst_paise", sa.BigInteger, nullable=False),
        sa.Column("sgst_paise", sa.BigInteger, nullable=False),
        sa.Column(
            "delivery_paise", sa.BigInteger, nullable=False, server_default="0"
        ),
        sa.Column("total_paise", sa.BigInteger, nullable=False),
        sa.Column("tax_rate_percent", sa.Float, nullable=False),
        sa.UniqueConstraint(
            "restaurant_id", "financial_year", "number", name="uq_invoice_series"
        ),
        # One document per supply, forever. A second tax invoice for one order
        # is a duplicate, not a correction.
        sa.UniqueConstraint("order_id", name="uq_invoice_order"),
    )
    op.create_index("ix_invoices_restaurant_id", "invoices", ["restaurant_id"])
    op.create_index(
        "ix_invoices_restaurant_year", "invoices", ["restaurant_id", "financial_year"]
    )

    op.create_table(
        "invoice_lines",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column(
            "invoice_id",
            sa.Integer,
            sa.ForeignKey("invoices.id", ondelete="CASCADE"),
            nullable=False,
        ),
        # A description, NOT a foreign key to the dish: the dish may be renamed,
        # re-priced or deleted and the line may not change.
        sa.Column("description", sa.String(300), nullable=False),
        sa.Column("hsn_sac", sa.String(8), nullable=False),
        sa.Column("qty", sa.Integer, nullable=False),
        sa.Column("unit_paise", sa.BigInteger, nullable=False),
        sa.Column("line_paise", sa.BigInteger, nullable=False),
    )
    op.create_index("ix_invoice_lines_invoice_id", "invoice_lines", ["invoice_id"])


def downgrade() -> None:
    op.drop_index("ix_invoice_lines_invoice_id", table_name="invoice_lines")
    op.drop_table("invoice_lines")
    op.drop_index("ix_invoices_restaurant_year", table_name="invoices")
    op.drop_index("ix_invoices_restaurant_id", table_name="invoices")
    op.drop_table("invoices")
    op.drop_column("menu_items", "hsn_code")
    for column in (
        "sac_code",
        "state_code",
        "registered_address",
        "legal_name",
        "gstin",
    ):
        op.drop_column("restaurants", column)
