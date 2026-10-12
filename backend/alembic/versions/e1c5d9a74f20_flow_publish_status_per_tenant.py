"""Record each tenant's flow publish status, per flow.

⚠️ **BECAUSE "IS THE FLOW PUBLISHED" WAS A DEPLOYMENT-WIDE BOOLEAN AND THE
ANSWER IS PER TENANT (§226).** `ordering_table_flow_published` and
`ordering_flow_v3_published` decide whether a send carries `mode: draft`, and
Meta refuses the mismatch from both sides:

    (#131009) Sending a flow in a draft state requires setting the mode to
    'draft'.

A Flow object belongs to one WABA, `ensure_order_flow` creates every one as a
DRAFT, and publishing is a deliberate per-tenant act. So the moment there are
two tenants the single flag is wrong for one of them — and since the flag is
true in production while a new tenant's flows are born DRAFT, the NEXT
restaurant onboarded would have had its dine-in form and its v3 checkout
refused at the wire, with the diner seeing the covering text and no form. That
is the exact symptom that started README §223.

Nullable and empty by default: an account with nothing recorded falls back to
the deployment flag, so this changes no behaviour until a status is observed.

Revision ID: e1c5d9a74f20
Revises: b7e4c1a90f33
"""

from alembic import op
import sqlalchemy as sa

revision = "e1c5d9a74f20"
down_revision = "b7e4c1a90f33"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # ⚠️ ONE JSON COLUMN RATHER THAN SEVEN BOOLEANS. The flows are already
    # seven columns that `flows.FLOWS` exists to keep in step, and this
    # repository has paid four times for a list of them retyped somewhere else.
    # Keyed by the id column's own name, so there is nothing new to keep in
    # step: `{"table_flow_id": "PUBLISHED", "cart_flow_v3_id": "DRAFT"}`.
    op.add_column(
        "whatsapp_accounts",
        sa.Column("flow_status", sa.JSON(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("whatsapp_accounts", "flow_status")
