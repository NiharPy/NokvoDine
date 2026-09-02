"""orders.service_paise and invoices.service_paise — NOKVO's fee per order

Revision ID: f19d4b7c3e26
Revises: e37a5c92b104
Create Date: 2026-09-02

HAND-WRITTEN, per README §56.

⚠️ ITS OWN COLUMN ON BOTH TABLES, AND THE REASON IS THE TAX INVOICE. §65 issues
that document in the RESTAURANT's name under the RESTAURANT's GSTIN, so anything
inside `taxable_paise` is turnover they declare to the tax authority. The ₹7.50
per order is NOKVO AI LLP's income, collected alongside the food.

Folding it into the taxable value would overstate a restaurant's turnover and
file a third party's income inside their GST return. So it is separable at every
stage — cart, order, invoice — rather than reconstructed later by subtraction.

⚠️ `server_default="0"`, NOT NULL. Every order placed before today genuinely was
not charged this, and zero says that; a null would make `sum(service_paise)`
over a month return null rather than the amount actually collected.
"""

from collections.abc import Sequence
from typing import Union

import sqlalchemy as sa
from alembic import op

revision: str = "f19d4b7c3e26"
down_revision: Union[str, Sequence[str], None] = "e37a5c92b104"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    for table in ("orders", "invoices"):
        op.add_column(
            table,
            sa.Column(
                "service_paise",
                sa.BigInteger,
                nullable=False,
                server_default="0",
            ),
        )


def downgrade() -> None:
    for table in ("orders", "invoices"):
        op.drop_column(table, "service_paise")
