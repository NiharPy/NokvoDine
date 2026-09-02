"""mfa_credentials and mfa_recovery_codes, and the ultraadmin role

Revision ID: a71c4e8d5b93
Revises: f19d4b7c3e26
Create Date: 2026-09-02

HAND-WRITTEN, per README §56.

⚠️ THE `ultraadmin` ROLE NEEDS NO DDL AT ALL, exactly as `app/models/user.py`
predicted when it chose `native_enum=False`: the column is VARCHAR with no CHECK
constraint, so a third value is a one-line model change. That prediction was
made months before anything needed it and it held.

⚠️ THIS MIGRATION ENFORCES NOTHING. It creates the tables so that
`python -m app.mfa enrol` can run BEFORE the sign-in check ships. Deploying the
enforcement against accounts that have not enrolled locks them out, and §70's
rollback restores containers rather than console access — so the order is:
tables, enrol, verify with `python -m app.mfa status`, and only then the check.
"""

from collections.abc import Sequence
from typing import Union

import sqlalchemy as sa
from alembic import op

revision: str = "a71c4e8d5b93"
down_revision: Union[str, Sequence[str], None] = "f19d4b7c3e26"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "mfa_credentials",
        sa.Column("id", sa.Integer, primary_key=True),
        # ⚠️ UNIQUE, SO A RE-ENROL REPLACES RATHER THAN ACCUMULATES. Two live
        # secrets for one account would mean revoking a lost phone revoked
        # nothing.
        sa.Column(
            "user_id",
            sa.Integer,
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
            unique=True,
        ),
        # Fernet-encrypted. A TOTP secret is a shared symmetric key, not a
        # password hash — anyone holding it mints valid codes forever.
        sa.Column("secret_encrypted", sa.String(512), nullable=False),
        # Null until a code the secret generates has actually been typed back:
        # a mistyped QR scan otherwise produces a healthy-looking row and an
        # account locked out of itself.
        sa.Column("confirmed_at", sa.DateTime(timezone=True), nullable=True),
        # The last step spent, so a code observed in transit cannot be replayed
        # for the rest of its 30-second window.
        sa.Column("last_used_step", sa.Integer, nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index(
        "ix_mfa_credentials_user_id", "mfa_credentials", ["user_id"]
    )

    op.create_table(
        "mfa_recovery_codes",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column(
            "user_id",
            sa.Integer,
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        # ⚠️ HASHED, NOT ENCRYPTED, AND THE DIFFERENCE IS DELIBERATE. The secret
        # above must be read back to verify a code, so it has to be reversible.
        # A recovery code is only ever compared, so it is hashed and a database
        # read yields nothing usable.
        sa.Column("code_hash", sa.String(64), nullable=False),
        sa.Column("used_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index(
        "ix_mfa_recovery_codes_user_id", "mfa_recovery_codes", ["user_id"]
    )
    op.create_index(
        "ix_mfa_recovery_codes_code_hash", "mfa_recovery_codes", ["code_hash"]
    )


def downgrade() -> None:
    op.drop_index("ix_mfa_recovery_codes_code_hash", table_name="mfa_recovery_codes")
    op.drop_index("ix_mfa_recovery_codes_user_id", table_name="mfa_recovery_codes")
    op.drop_table("mfa_recovery_codes")
    op.drop_index("ix_mfa_credentials_user_id", table_name="mfa_credentials")
    op.drop_table("mfa_credentials")
