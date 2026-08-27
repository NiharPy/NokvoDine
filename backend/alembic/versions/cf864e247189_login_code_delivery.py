"""login code delivery status

Splits "Graph accepted it" from "it reached a handset", and stores the message
id that connects the two.

WHY, IN ONE INCIDENT. On 2026-08-27 a WABA with no currency configured accepted
every login code with an HTTP 200 and delivered none of them. `delivered_at`
was set from that 200, so the database showed a green tick for codes nobody
received. Meta reported the real outcome — `failed`, with "your WhatsApp
Business account currency is not configured" — on a `statuses` webhook that
`routing.iter_statuses` had been written to parse and that nothing ever called.

    accepted_at   Graph returned 200. Means QUEUED.
    delivered_at  a `delivered` status webhook. Means it arrived.
    failed_at     a `failed` status webhook, with Meta's own words in
                  `last_error` — they are addressed to whoever must fix it.

`message_id` is the only identifier a status webhook carries back: no phone
number, no code. Without it a status cannot be matched to the code it belongs
to, which is why it is indexed.

Existing rows keep whatever `delivered_at` they had. There is exactly one, from
the incident, and it was never delivered — but rewriting history to say so
would be a guess dressed as data.

Revision ID: cf864e247189
Revises: 071fb6f39c1a
Create Date: 2026-08-27

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'cf864e247189'
down_revision: Union[str, Sequence[str], None] = '071fb6f39c1a'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    with op.batch_alter_table("login_codes") as batch:
        batch.add_column(sa.Column("message_id", sa.String(length=128), nullable=True))
        batch.add_column(
            sa.Column("accepted_at", sa.DateTime(timezone=True), nullable=True)
        )
        batch.add_column(
            sa.Column("failed_at", sa.DateTime(timezone=True), nullable=True)
        )
    # Every inbound status is looked up by this and almost none of them match,
    # so the index is what keeps a busy WABA's status traffic cheap.
    op.create_index("ix_login_codes_message_id", "login_codes", ["message_id"])


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index("ix_login_codes_message_id", table_name="login_codes")
    with op.batch_alter_table("login_codes") as batch:
        batch.drop_column("failed_at")
        batch.drop_column("accepted_at")
        batch.drop_column("message_id")
