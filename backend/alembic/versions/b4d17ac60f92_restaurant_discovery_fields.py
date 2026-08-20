"""restaurant discovery fields: coordinates, whatsapp number, demo flag

Revision ID: b4d17ac60f92
Revises: e9c2a7d41b83
Create Date: 2026-08-19

Additive only, and every column is nullable or defaulted so existing rows keep
their exact current behaviour. Nothing here is read by the console or by the
per-restaurant WhatsApp path; all four columns serve the central discovery
surface.

  * `latitude` / `longitude` are NULL for every existing restaurant. Discovery
    must stay correct for those rows — they rank on the other signals and are
    never described as near or far. A NULL coordinate means "we don't know
    where this is", and the one thing ranking may not do with that is guess.
  * `whatsapp_phone` is NULL for every existing restaurant, so the ordering
    handoff falls back to the shared number with the restaurant slug written
    into the prefilled message. No diner hits a dead link because of this
    migration.
  * `is_demo` defaults false, so no existing restaurant is suddenly a demo
    listing. It is indexed because the discovery query filters on it on every
    request, and because clearing seeded listings once real restaurants onboard
    should be one DELETE — the same reason `orders.is_demo` is indexed.

No backfill. Populating coordinates for real restaurants is an onboarding
question, not a migration: guessing a lat/long from a free-text delivery area
would write a plausible wrong answer into a column everything downstream then
trusts.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

# revision identifiers, used by Alembic.
revision: str = "b4d17ac60f92"
down_revision: Union[str, Sequence[str], None] = "e9c2a7d41b83"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("restaurants", sa.Column("latitude", sa.Float(), nullable=True))
    op.add_column("restaurants", sa.Column("longitude", sa.Float(), nullable=True))
    op.add_column(
        "restaurants", sa.Column("whatsapp_phone", sa.String(length=20), nullable=True)
    )
    # server_default so the NOT NULL holds for rows that already exist; the
    # model-side default covers everything inserted from here on.
    op.add_column(
        "restaurants",
        sa.Column(
            "is_demo", sa.Boolean(), nullable=False, server_default=sa.false()
        ),
    )
    op.create_index(
        "ix_restaurants_is_demo", "restaurants", ["is_demo"], unique=False
    )


def downgrade() -> None:
    op.drop_index("ix_restaurants_is_demo", table_name="restaurants")
    op.drop_column("restaurants", "is_demo")
    op.drop_column("restaurants", "whatsapp_phone")
    op.drop_column("restaurants", "longitude")
    op.drop_column("restaurants", "latitude")
