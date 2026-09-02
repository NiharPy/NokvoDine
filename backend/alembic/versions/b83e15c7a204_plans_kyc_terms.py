"""plans, subscriptions, restaurant_documents, terms_acceptances, and two columns

Revision ID: b83e15c7a204
Revises: a71c4e8d5b93
Create Date: 2026-09-02

HAND-WRITTEN, per README §56.

⚠️ ADDITIVE ONLY, AND DELIBERATELY SO. Every restaurant that exists today
predates plans, documents and terms. Nothing here backfills them and nothing
here adds a NOT NULL that an existing row could not satisfy — the requirement
that a restaurant HAS these is enforced at onboarding, on new restaurants, not
by a migration that would otherwise have to invent an agreement nobody made.

⚠️ `mfa_grace_ends_at` IS NULLABLE AND STAYS NULL HERE. Null means "no grace",
which is the strict reading — so this migration alone cannot let anybody in. The
grace window for existing staff is granted deliberately, by an operator, in the
same sitting as the enforcement deploy. A migration that helpfully set a default
would silently open a password-only window on every staff account.
"""

from collections.abc import Sequence
from typing import Union

import sqlalchemy as sa
from alembic import op

revision: str = "b83e15c7a204"
down_revision: Union[str, Sequence[str], None] = "a71c4e8d5b93"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # ------------------------------------------------------------------ plans
    #
    # The per-environment half of a plan: what Razorpay calls it. The
    # definitions live in `app/models/plan.py`; only the id is data, because a
    # Razorpay plan id differs between Test and Live mode.
    op.create_table(
        "plans",
        sa.Column("code", sa.String(32), primary_key=True),
        sa.Column("razorpay_plan_id", sa.String(64), nullable=True),
        sa.Column("razorpay_amount_paise", sa.BigInteger, nullable=True),
        sa.Column("synced_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )

    # ---------------------------------------------------------- subscriptions
    op.create_table(
        "subscriptions",
        sa.Column("id", sa.Integer, primary_key=True),
        # ⚠️ UNIQUE: two mandates charging one kitchen, where cancelling one
        # leaves the other collecting, is the failure this prevents.
        sa.Column(
            "restaurant_id",
            sa.Integer,
            sa.ForeignKey("restaurants.id", ondelete="CASCADE"),
            nullable=False,
            unique=True,
        ),
        # Not an FK to `plans`: that table carries per-environment ids and may
        # legitimately be empty, and a subscription must not be unwritable
        # because billing has not been wired up yet.
        sa.Column("plan_code", sa.String(32), nullable=False),
        sa.Column(
            "status",
            sa.String(32),
            nullable=False,
            server_default="pending_mandate",
        ),
        # What was COMMITTED to, never what was paid — nothing is collected
        # upfront, so these bound an obligation rather than a balance.
        sa.Column("term_months", sa.Integer, nullable=False),
        sa.Column("term_started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("term_ends_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "razorpay_subscription_id", sa.String(64), nullable=True, unique=True
        ),
        sa.Column("razorpay_short_url", sa.String(500), nullable=True),
        # Written by the WEBHOOK, never by a browser redirect.
        sa.Column("last_charge_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_charge_paise", sa.BigInteger, nullable=True),
        sa.Column(
            "charges_collected", sa.Integer, nullable=False, server_default="0"
        ),
        sa.Column("past_due_since", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_checked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_subscriptions_restaurant_id", "subscriptions", ["restaurant_id"])
    op.create_index("ix_subscriptions_status", "subscriptions", ["status"])
    op.create_index(
        "ix_subscriptions_status_checked", "subscriptions", ["status", "last_checked_at"]
    )
    op.create_index(
        "ix_subscriptions_razorpay_subscription_id",
        "subscriptions",
        ["razorpay_subscription_id"],
    )

    # ---------------------------------------------------- restaurant_documents
    op.create_table(
        "restaurant_documents",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column(
            "restaurant_id",
            sa.Integer,
            sa.ForeignKey("restaurants.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("kind", sa.String(32), nullable=False),
        # The object key inside the PRIVATE prefix. ⚠️ NOT A URL: there is no
        # address for this object valid longer than a few minutes, and storing
        # one would create a durable link to a document meant to have none.
        sa.Column("blob_name", sa.String(300), nullable=False),
        sa.Column("content_type", sa.String(80), nullable=False),
        sa.Column("size_bytes", sa.Integer, nullable=False),
        sa.Column("original_filename", sa.String(255), nullable=True),
        sa.Column(
            "uploaded_by_user_id",
            sa.Integer,
            sa.ForeignKey("users.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("uploaded_at", sa.DateTime(timezone=True), nullable=False),
        # ⚠️ UPLOADED IS NOT VERIFIED. A file arriving proves somebody had a
        # file; that it is the right one, for the right entity, and legible is a
        # judgement a person makes.
        sa.Column(
            "verified_by_user_id",
            sa.Integer,
            sa.ForeignKey("users.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("verified_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("rejected_reason", sa.String(300), nullable=True),
        # One live document per kind — two incorporation certificates is not a
        # richer record, it is an unanswerable question about which was checked.
        sa.UniqueConstraint("restaurant_id", "kind", name="uq_document_kind"),
    )
    op.create_index(
        "ix_restaurant_documents_restaurant_id", "restaurant_documents", ["restaurant_id"]
    )
    op.create_index(
        "ix_restaurant_documents_verified", "restaurant_documents", ["verified_at"]
    )

    # ------------------------------------------------------ terms_acceptances
    op.create_table(
        "terms_acceptances",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column(
            "restaurant_id",
            sa.Integer,
            sa.ForeignKey("restaurants.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("version", sa.String(8), nullable=False),
        # Hashed, never stored: a link that reaches a phone over WhatsApp ends
        # up in backups and screenshots. Same rule as `self_delivery/tokens.py`.
        sa.Column("token_hash", sa.String(64), nullable=False, unique=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        # ⚠️ NULL UNTIL ACCEPTED. The row exists from the moment the link is
        # minted, so "asked and not yet answered" is a fact the console shows
        # rather than an absence it infers.
        sa.Column("accepted_at", sa.DateTime(timezone=True), nullable=True),
        # The evidence that distinguishes the owner's phone from the rep's
        # laptop, which is the entire reason for this design.
        sa.Column("accepted_ip", sa.String(45), nullable=True),
        sa.Column("accepted_user_agent", sa.String(300), nullable=True),
        sa.Column("accepted_name", sa.String(120), nullable=True),
        sa.Column(
            "sent_by_user_id",
            sa.Integer,
            sa.ForeignKey("users.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("restaurant_id", "version", name="uq_terms_version"),
    )
    op.create_index(
        "ix_terms_acceptances_restaurant_id", "terms_acceptances", ["restaurant_id"]
    )
    op.create_index(
        "ix_terms_acceptances_token_hash", "terms_acceptances", ["token_hash"]
    )
    op.create_index(
        "ix_terms_acceptances_pending",
        "terms_acceptances",
        ["restaurant_id", "accepted_at"],
    )

    # ----------------------------------------------------------- two columns
    #
    # The PAN of the business, beside the GSTIN and legal name the invoicing
    # work already added. Nullable: every existing restaurant predates it.
    op.add_column(
        "restaurants", sa.Column("business_pan", sa.String(10), nullable=True)
    )
    # See the module docstring: NULL means no grace, which is the strict
    # reading, so this migration alone cannot let anybody in.
    op.add_column(
        "users",
        sa.Column("mfa_grace_ends_at", sa.DateTime(timezone=True), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("users", "mfa_grace_ends_at")
    op.drop_column("restaurants", "business_pan")

    op.drop_index("ix_terms_acceptances_pending", table_name="terms_acceptances")
    op.drop_index("ix_terms_acceptances_token_hash", table_name="terms_acceptances")
    op.drop_index("ix_terms_acceptances_restaurant_id", table_name="terms_acceptances")
    op.drop_table("terms_acceptances")

    op.drop_index("ix_restaurant_documents_verified", table_name="restaurant_documents")
    op.drop_index(
        "ix_restaurant_documents_restaurant_id", table_name="restaurant_documents"
    )
    op.drop_table("restaurant_documents")

    for name in (
        "ix_subscriptions_razorpay_subscription_id",
        "ix_subscriptions_status_checked",
        "ix_subscriptions_status",
        "ix_subscriptions_restaurant_id",
    ):
        op.drop_index(name, table_name="subscriptions")
    op.drop_table("subscriptions")

    op.drop_table("plans")
