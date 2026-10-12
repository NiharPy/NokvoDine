"""Whether a table runs a tab is a per-restaurant commercial term.

⚠️ **IT WAS A DEPLOYMENT-WIDE BOOLEAN AND IT DECIDES HOW A KITCHEN GETS PAID
(§230).** `DINE_IN_RUNNING_TAB` changes what a diner is told after every round,
whether §209's round confirmation and "Order more" button are reachable, and
whether a dine-in order is born `new` or `pending_payment`. A kitchen charging
per round and a kitchen running a tab cannot both be right about one switch, so
the moment there are two tenants one of them is wrong about its own money.

Defaults true and backfills every existing row: that is the behaviour §205
built and the value production was already set to, so no kitchen changes how it
charges because of this migration.

Revision ID: c3b8d1f64a09
Revises: a7f2e04b91c3
"""

from alembic import op
import sqlalchemy as sa

revision = "c3b8d1f64a09"
down_revision = "a7f2e04b91c3"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "restaurants",
        sa.Column(
            "dine_in_running_tab",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("true"),
        ),
    )
    # Explicit, even though the server default covers it: a reader should not
    # have to know whether `add_column` backfills to know what existing rows
    # now say.
    op.execute("UPDATE restaurants SET dine_in_running_tab = true")


def downgrade() -> None:
    op.drop_column("restaurants", "dine_in_running_tab")
