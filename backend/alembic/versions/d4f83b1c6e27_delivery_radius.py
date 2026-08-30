"""how far a kitchen will deliver

The other half of `c7e21a4f9d30`. That migration gave an order somewhere to go;
this one lets a restaurant say where it will not.

NULLABLE, AND NULL IS THE WORKING DEFAULT. Every restaurant on the platform
keeps accepting orders from everywhere until somebody sets a number — a
migration that silently narrowed delivery areas would be a migration that lost
orders overnight. It is checked against the address's coordinates, which only
exist once Google has resolved it, so an ungeocoded address skips the check
rather than being refused by it (`app/chat/address.py:too_far`).

No backfill and no default. A radius nobody chose is a guess about a business we
do not run.

Revision ID: d4f83b1c6e27
Revises: c7e21a4f9d30
Create Date: 2026-08-29

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'd4f83b1c6e27'
down_revision: Union[str, Sequence[str], None] = 'c7e21a4f9d30'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column(
        "restaurants", sa.Column("delivery_radius_km", sa.Float(), nullable=True)
    )


def downgrade() -> None:
    """Downgrade schema.

    The column goes and every restaurant delivers everywhere again, which is
    where they all started. Nothing else depends on it.
    """
    op.drop_column("restaurants", "delivery_radius_km")
