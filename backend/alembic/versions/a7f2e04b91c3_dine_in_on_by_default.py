"""Dine-in is on by default, and backfill the restaurants already here.

⚠️ **BECAUSE THE ONLY THING THAT COULD SET IT WAS AN ENGINEER (§227).** §196
added `restaurants.dine_in_enabled`, found that nothing wrote it, and built
`app/dine_in/enable.py` — a terminal command, now behind a GitHub workflow.
Onboarding does not write it, the console has no field, no API PATCHes it. So
every restaurant onboarded arrived with table ordering off and stayed that way
until somebody remembered to dispatch a workflow, which is §196's own complaint
("a capability column with no mechanism to set it is a feature that cannot be
turned on") one level up.

Every restaurant gets every feature. A kitchen that does not do table service
has no tables, and `_seat_from_scan` already requires an active table row
matching the scanned code — so this grants nothing to a restaurant that cannot
use it.

⚠️ THE BACKFILL IS THE POINT OF THE SECOND STATEMENT. A changed `server_default`
applies to rows inserted afterwards, so without the UPDATE every restaurant that
already exists keeps the old answer — and "all restaurants" has to include the
ones already here.

Revision ID: a7f2e04b91c3
Revises: e1c5d9a74f20
"""

from alembic import op
import sqlalchemy as sa

revision = "a7f2e04b91c3"
down_revision = "e1c5d9a74f20"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("restaurants") as batch:
        batch.alter_column(
            "dine_in_enabled",
            existing_type=sa.Boolean(),
            existing_nullable=False,
            server_default=sa.text("true"),
        )
    op.execute("UPDATE restaurants SET dine_in_enabled = true")


def downgrade() -> None:
    # ⚠️ THE BACKFILL IS NOT REVERSED. Which restaurants had dine-in on before
    # this ran is not recorded anywhere, so turning them all off would be a
    # guess that silently stops table orders at a kitchen that was taking them.
    # The default goes back; the rows keep whatever they now say.
    with op.batch_alter_table("restaurants") as batch:
        batch.alter_column(
            "dine_in_enabled",
            existing_type=sa.Boolean(),
            existing_nullable=False,
            server_default=sa.text("false"),
        )
