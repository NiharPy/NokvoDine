"""canonical owner_phone, and which number sent a login code

TWO CHANGES, ONE INCIDENT.

On 2026-08-28 no restaurant owner had ever successfully signed in, and there
were two independent reasons.

THE FIRST IS IN THIS TABLE. `restaurants.owner_phone` held the same human's
number in two different shapes:

    id 97  Deccan Dum         owner_phone = '917569672503'
    id 98  Nihar's biriyani   owner_phone = '7569672503'

Both satisfied the schema validator, which asked for 8-15 digits and got them.
Sign-in matched the column against the digits the caller typed, so whether an
owner could sign in — and which of their restaurants they reached — depended on
whether they happened to include their country code. This rewrites every row to
E.164 without the '+', the shape `whatsapp_phone` already uses and `wa.me`
links require. `app/identity/phone.py` is now the only place that decides what
a number means, and the schema validator calls it, so new rows cannot drift.

Rows this cannot parse are LEFT EXACTLY AS FOUND. A number too short or too
long to be real is a data-entry mistake, and guessing at it would replace a
visibly wrong value with an invisibly wrong one. `app/identity/phone.py:
candidates` still matches legacy spellings on read, so nothing this migration
skips becomes unreachable.

THE SECOND IS `login_codes.sent_from`. Sign-in had exactly one sender —
NOKVO's platform number — which was a Meta TEST number permanently stuck at
`name_status: PENDING_REVIEW`, so Meta refused every code with 131037.
`app/identity/sender.py` now falls back to the restaurant's own connected
number, which means "which number sent this?" has an answer worth recording:
the platform number fails for every restaurant at once, a restaurant's own
number fails for one.

Existing rows get NULL, which reads correctly: they were all sent before there
was a choice.

Revision ID: b3d17c904e55
Revises: 5882f6eca568
Create Date: 2026-08-28

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'b3d17c904e55'
down_revision: Union[str, Sequence[str], None] = '5882f6eca568'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column(
        "login_codes", sa.Column("sent_from", sa.String(length=16), nullable=True)
    )

    # CANONICALISED IN PYTHON, NOT IN SQL. The rules — strip an international
    # access prefix, leave anything already carrying a country code alone,
    # prepend the default to anything national — are the same rules sign-in
    # applies on every request, and expressing them twice in two languages is
    # how the two drift apart. Importing the one implementation means a change
    # to it cannot leave the database behind.
    from app.identity.phone import to_e164

    rows = op.get_bind().execute(
        sa.text(
            "SELECT id, owner_phone FROM restaurants WHERE owner_phone IS NOT NULL"
        )
    ).fetchall()

    for row_id, phone in rows:
        canonical = to_e164(phone)
        if canonical and canonical != phone:
            op.get_bind().execute(
                sa.text(
                    "UPDATE restaurants SET owner_phone = :p WHERE id = :i"
                ),
                {"p": canonical, "i": row_id},
            )


def downgrade() -> None:
    """Downgrade schema.

    The column goes; the phone numbers stay canonical. Restoring them would
    mean remembering which rows were rewritten, and the rewritten form is
    correct — a downgrade is for undoing a schema change, not for reinstating a
    data defect.
    """
    op.drop_column("login_codes", "sent_from")
