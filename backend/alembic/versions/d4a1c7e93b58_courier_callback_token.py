"""One callback URL per restaurant's own courier account.

Revision ID: d4a1c7e93b58
Revises: c9f1e7b4a253
Create Date: 2026-09-16

HAND-WRITTEN, per README §56.

⚠️ **THIS EXISTS BECAUSE EVERY RESTAURANT HOLDS ITS OWN PIDGE ACCOUNT.** The
courier webhook authenticates with `DELIVERY_CALLBACK_TOKEN`, which is
platform-wide — the right shape for Uber, where one app-level account is
registered once by us, and the wrong shape for a provider whose account belongs
to the restaurant. Somebody has to put a URL into THEIR Pidge account, and the
platform token in a tenant's hands is a key that pushes a status onto any other
tenant's delivery.

⚠️ AND IT IS WHAT LETS THE LOOKUP NAME A TENANT. `handle_callback` resolved a
delivery by `(provider, external_id)` alone. That is sound while external ids
come from one account and are therefore globally unique; it is unsound with many
accounts, because a provider's ids need only be unique within one. A token that
identifies the account gives the handler a `restaurant_id` to scope by.

UNIQUE, and NULL repeats freely under a unique constraint in SQL — which is what
is wanted here: every account connected before this existed carries NULL until
it is next connected or the token is minted from the console, and they all
coexist.

Nothing is backfilled. A token is a credential; minting one for an account
nobody asked to mint it for would create a live URL that no one knows exists.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "d4a1c7e93b58"
down_revision = "c9f1e7b4a253"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # `batch_alter_table`, the idiom `c3d81f6a4e29` uses for the same job —
    # a per-tenant token with a unique constraint. SQLite has no ALTER for
    # constraints at all, so a bare `create_unique_constraint` would work on
    # Postgres and fail against the offline database this repo tests with.
    with op.batch_alter_table("courier_accounts") as batch:
        batch.add_column(sa.Column("callback_token", sa.String(length=64)))
        # Two accounts sharing a token would make the callback's tenant
        # resolution a coin flip — which is the whole thing this column exists
        # to stop being one.
        batch.create_unique_constraint(
            "uq_courier_account_callback_token", ["callback_token"]
        )


def downgrade() -> None:
    with op.batch_alter_table("courier_accounts") as batch:
        batch.drop_constraint("uq_courier_account_callback_token", type_="unique")
        batch.drop_column("callback_token")
