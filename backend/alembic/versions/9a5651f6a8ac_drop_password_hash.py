"""drop users.password_hash — README §76

TWO THINGS IN ONE MIGRATION, AND NEITHER IS OPTIONAL.

THE MERGE. `alembic/versions` had TWO HEADS going into this change —
`10eec4108bf9` (google_login) and `a3e17f4c82b9` (delivery_router), landed
independently and never joined. `alembic upgrade head` in
`scripts/deploy.sh:45` means "upgrade to THE head", and Alembic refuses that
verb the moment there is more than one: "Multiple head revisions are present
for given argument 'head'". Nothing before this revision noticed, because
nothing before this revision needed to run after both. This one does, so it
is also the fix — `down_revision` below names both, which is how Alembic
expresses "this follows the merge of these two lines" rather than picking one
arbitrarily and orphaning the other.

THE DROP. `users.password_hash` has had no reader since `app/api/auth.py`'s
`login` and `PUT /password` routes were deleted the same day: staff sign in
with Google and a TOTP code, owners with a WhatsApp one-time code, and nothing
in this codebase hashes or checks a password any more.

⚠️ THE GUARD RUNS BEFORE THE DROP, AND IT IS NOT OPTIONAL EITHER. §74.5 drew
this line for `staff_google_only` — "a switch enforced on a guess is a
lockout whose only repair is production database access" — and dropping the
column a staff row's ONLY credential lived in is that exact switch, just
irreversible where a boolean flag was not. A staff account that has never
signed in with Google (no `google_sub`) and was never even provisioned for it
(no `google_email`) has no way in at all once this column is gone, and nobody
can fix it without editing the database directly. So `upgrade()` counts staff
rows in that state and refuses outright — printing the exact command
(`python -m app.promote <name> --google-email <addr>@<org domain>`) that
closes each one — rather than dropping into an incident silently. This is
`python -m app.promote --audit` made mechanical: the same check, run where a
deploy cannot skip it by accident.

Revision ID: 9a5651f6a8ac
Revises: 10eec4108bf9, a3e17f4c82b9
Create Date: 2026-09-03

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "9a5651f6a8ac"
down_revision: Union[str, Sequence[str], None] = ("10eec4108bf9", "a3e17f4c82b9")
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    unprovisioned = op.get_bind().execute(
        sa.text(
            "SELECT name FROM users "
            "WHERE role IN ('superadmin', 'ultraadmin') "
            "AND google_sub IS NULL AND google_email IS NULL "
            "ORDER BY name"
        )
    ).scalars().all()

    if unprovisioned:
        names = ", ".join(unprovisioned)
        raise RuntimeError(
            "refusing to drop users.password_hash: "
            f"{len(unprovisioned)} staff account(s) have no Google credential "
            f"at all ({names}). Provision each one first — for every name "
            "above:\n"
            "    python -m app.promote <name> --google-email <addr>@<org domain>\n"
            "then re-run this migration. `python -m app.promote --audit` shows "
            "every staff row's binding state."
        )

    op.drop_column("users", "password_hash")


def downgrade() -> None:
    """The column returns; the hashes do not.

    Every hash this column ever held is gone the moment `upgrade()` runs, and
    nothing recovers them — a downgrade restores the SCHEMA a rollback needs,
    not credentials nobody could use again anyway (staff sign in with Google
    now; nothing would ever write this column again even nullable).
    """
    op.add_column(
        "users", sa.Column("password_hash", sa.String(length=255), nullable=True)
    )
