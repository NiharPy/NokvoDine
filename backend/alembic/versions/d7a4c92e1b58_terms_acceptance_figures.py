"""Two columns: the figures the agreement STATED when it was accepted.

HAND-WRITTEN, per README §56.

v4 is the first version of the restaurant agreement that is a TEMPLATE rather
than a page: §174 let a rep agree any monthly price between ₹2,500 and ₹7,500,
and v3's "All plans are ₹7,500 per month" was false for every negotiated deal.
So v4 leaves the price and the term blank and they are rendered per restaurant.

⚠️ **WHICH MEANS "THEY ACCEPTED v4" NO LONGER IDENTIFIES WHAT THEY READ.** The
version names a template; the figures rendered into it are the other half of the
document. `terms_acceptances` exists to answer what a dispute would actually ask
about — which version, at what time, from which address, under whose typed name
— and from v4 that list has to include the numbers on the page.

⚠️ **A SNAPSHOT, NOT A JOIN.** Reading the price off `subscriptions` at dispute
time would answer with whatever it says THEN. Same reason `orders.
unit_price_paise` is a snapshot rather than a lookup against a menu that moves.

⚠️ **AND NULLABLE, WHICH IS THE ONE CASE A NULL IS HONEST.** Every acceptance of
v1, v2 and v3 was of a document quoting a fixed ₹7,500, with nothing
per-restaurant on it. NULL here means "that version carried no figures", which
is true of those rows and can never be true of a v4 one — `app/api/terms.py`
writes both on accept.

Revision ID: d7a4c92e1b58
Revises: c5e8b21d7f03
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "d7a4c92e1b58"
down_revision = "c5e8b21d7f03"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "terms_acceptances",
        sa.Column("monthly_paise", sa.BigInteger(), nullable=True),
    )
    op.add_column(
        "terms_acceptances",
        sa.Column("term_months", sa.Integer(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("terms_acceptances", "term_months")
    op.drop_column("terms_acceptances", "monthly_paise")
