"""whatsapp account platform type

Records whether a restaurant's number is hosted by Meta or still lives on the
restaurant's own WhatsApp Business app.

WHY IT MATTERS. A number belongs to one WhatsApp account at a time, so the
ordinary Cloud API path requires an owner to delete the account they run their
business on — which no rep can talk a working kitchen into. Meta's Coexistence
flow connects the number without freeing it. The two paths differ in exactly
one call: a coexistence number is ALREADY registered, and calling register on
it fails.

DERIVED FROM META, NOT FROM THE POPUP. Graph reports platform_type on the phone
number; the browser is also told which path the owner chose, and the browser is
not evidence — the same rule that governs waba_id.

Nullable: every account onboarded before this predates the field, and a null
has to read as "we never asked" rather than as "Cloud API".

Revision ID: 5882f6eca568
Revises: cf864e247189
Create Date: 2026-08-27

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '5882f6eca568'
down_revision: Union[str, Sequence[str], None] = 'cf864e247189'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    with op.batch_alter_table("whatsapp_accounts") as batch:
        batch.add_column(
            sa.Column("platform_type", sa.String(length=32), nullable=True)
        )


def downgrade() -> None:
    """Downgrade schema."""
    with op.batch_alter_table("whatsapp_accounts") as batch:
        batch.drop_column("platform_type")
