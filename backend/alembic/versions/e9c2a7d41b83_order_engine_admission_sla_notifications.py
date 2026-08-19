"""order engine: admission control, acceptance SLA, notifications

Revision ID: e9c2a7d41b83
Revises: d5b83f1c9a47
Create Date: 2026-08-19

Everything here is additive, and every new column is nullable or defaulted so
existing rows keep their exact current behaviour:

  * `restaurants.opens_at` / `closes_at` are NULL, which
    `app/orders/admission.py` treats as always open. This migration must not
    retroactively close a single restaurant.
  * `accepts_orders` defaults true and `max_concurrent_orders` defaults 0
    (no limit).
  * `acceptance_sla_minutes` defaults 20 — generous, and per restaurant rather
    than a global constant, because this timer auto-cancels real orders.
  * `orders.accepted_at` is NULL for every existing row. The SLA sweeper only
    ever touches orders at `new` with a NULL `accepted_at`, so on first run it
    WILL see the historical backlog. That is intended: those orders (the oldest
    22.8h) are exactly what it exists to clean up.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = 'e9c2a7d41b83'
down_revision: Union[str, Sequence[str], None] = 'd5b83f1c9a47'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    # ------------------------------------------------ restaurant operating rules
    op.add_column('restaurants', sa.Column('opens_at', sa.Time(), nullable=True))
    op.add_column('restaurants', sa.Column('closes_at', sa.Time(), nullable=True))
    op.add_column(
        'restaurants',
        sa.Column('timezone', sa.String(length=48), nullable=False,
                  server_default='Asia/Kolkata'),
    )
    op.add_column(
        'restaurants',
        sa.Column('accepts_orders', sa.Boolean(), nullable=False,
                  server_default=sa.true()),
    )
    op.add_column(
        'restaurants',
        sa.Column('max_concurrent_orders', sa.Integer(), nullable=False,
                  server_default='0'),
    )
    op.add_column(
        'restaurants',
        sa.Column('acceptance_sla_minutes', sa.Integer(), nullable=False,
                  server_default='20'),
    )

    # ------------------------------------------------------ order provenance
    op.add_column(
        'orders', sa.Column('accepted_at', sa.DateTime(timezone=True), nullable=True)
    )
    op.add_column(
        'orders',
        sa.Column(
            'cancelled_by',
            sa.Enum('diner', 'restaurant', 'system', name='cancelled_by',
                    native_enum=False),
            nullable=True,
        ),
    )
    op.add_column(
        'orders', sa.Column('cancellation_reason', sa.String(length=200), nullable=True)
    )
    op.add_column(
        'orders', sa.Column('sla_warned_at', sa.DateTime(timezone=True), nullable=True)
    )

    # --------------------------------------------------------- notifications
    op.create_table(
        'notifications',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('event_key', sa.String(length=80), nullable=False),
        sa.Column('diner_wa_id', sa.String(length=32), nullable=False),
        sa.Column('restaurant_id', sa.Integer(), nullable=True),
        sa.Column('order_code', sa.String(length=16), nullable=False),
        sa.Column(
            'kind',
            sa.Enum('order_accepted', 'order_preparing', 'order_out_for_delivery',
                    'order_completed', 'order_cancelled', 'order_slow',
                    name='notification_kind', native_enum=False),
            nullable=False,
        ),
        sa.Column('body', sa.Text(), nullable=False),
        sa.Column(
            'status',
            sa.Enum('pending', 'sent', 'skipped_window', 'skipped_opted_out',
                    'failed', name='notification_status', native_enum=False),
            nullable=False,
        ),
        sa.Column('attempts', sa.Integer(), nullable=False),
        sa.Column('last_error', sa.String(length=500), nullable=True),
        sa.Column('provider_message_id', sa.String(length=200), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('sent_at', sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(['restaurant_id'], ['restaurants.id'],
                                ondelete='SET NULL'),
        sa.PrimaryKeyConstraint('id'),
        # The idempotency mechanism, not an index for speed: WhatsApp has no
        # idempotency key on send, so the constraint failing IS what stops a
        # diner being messaged twice about one transition.
        sa.UniqueConstraint('event_key', name='uq_notification_event_key'),
    )
    op.create_index(op.f('ix_notifications_diner_wa_id'), 'notifications',
                    ['diner_wa_id'], unique=False)
    op.create_index(op.f('ix_notifications_restaurant_id'), 'notifications',
                    ['restaurant_id'], unique=False)
    op.create_index(op.f('ix_notifications_status'), 'notifications',
                    ['status'], unique=False)
    op.create_index('ix_notifications_order', 'notifications',
                    ['order_code'], unique=False)
    op.create_index(
        'ix_notifications_pending', 'notifications', ['status', 'id'],
        unique=False, postgresql_where=sa.text("status = 'pending'"),
        sqlite_where=sa.text("status = 'pending'"),
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_table('notifications')
    for column in ('sla_warned_at', 'cancellation_reason', 'cancelled_by',
                   'accepted_at'):
        op.drop_column('orders', column)
    for column in ('acceptance_sla_minutes', 'max_concurrent_orders',
                   'accepts_orders', 'timezone', 'closes_at', 'opens_at'):
        op.drop_column('restaurants', column)
