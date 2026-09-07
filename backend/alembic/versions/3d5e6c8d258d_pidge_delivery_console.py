"""courier_accounts verification/wallet columns, diner_addresses.state

Revision ID: 3d5e6c8d258d
Revises: 1de941d15892
Create Date: 2026-09-03

HAND-WRITTEN, per README §73.

Two unrelated additions that shipped together because both are needed before a
restaurant can connect its own Pidge account from the console and have it
actually book.

`courier_accounts` gains a console-connection story: `verified_at` and
`last_error` are the HTTP equivalent of what `python -m app.couriers probe`
already does over the CLI — nothing is trusted until it has been proven against
the real API. `funds_exhausted_at` / `funds_warned_at` / `balance_paise` /
`balance_checked_at` track a wallet, but ⚠️ NOT `delivery_wallets` (§58) — that
one is NOKVO-custodied and Razorpay-funded. This one is a wallet on the
PROVIDER'S OWN account, funded by the restaurant directly, and NOKVO never
holds the money. `balance_paise` starts as NULL: it is populated only when a
deployment has a configured Pidge balance endpoint, so NULL means "we cannot
see it", never zero — the same distinction §58 draws about a missing wallet row,
applied to a balance that may not be readable at all.

`diner_addresses.state` (Google's `administrative_area_level_1`) closes a gap
`app/delivery/pricing.py` has documented since §54: Pidge's create-order
refuses without `city`, `state` and `pincode`, and the column to carry `state`
never existed, so every checkout from a saved address reported `unquotable`.
Nullable, and stays null for every existing row — exactly "nothing has
geocoded this one yet", the same honest reading `city` and `pincode` already
get.
"""

from collections.abc import Sequence
from typing import Union

import sqlalchemy as sa
from alembic import op

revision: str = "3d5e6c8d258d"
down_revision: Union[str, Sequence[str], None] = "1de941d15892"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "courier_accounts",
        sa.Column("verified_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "courier_accounts",
        sa.Column("last_error", sa.String(500), nullable=True),
    )
    op.add_column(
        "courier_accounts",
        sa.Column("funds_exhausted_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "courier_accounts",
        sa.Column("funds_warned_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "courier_accounts",
        sa.Column("balance_paise", sa.BigInteger(), nullable=True),
    )
    op.add_column(
        "courier_accounts",
        sa.Column("balance_checked_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "diner_addresses",
        sa.Column("state", sa.String(80), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("diner_addresses", "state")
    op.drop_column("courier_accounts", "balance_checked_at")
    op.drop_column("courier_accounts", "balance_paise")
    op.drop_column("courier_accounts", "funds_warned_at")
    op.drop_column("courier_accounts", "funds_exhausted_at")
    op.drop_column("courier_accounts", "last_error")
    op.drop_column("courier_accounts", "verified_at")
