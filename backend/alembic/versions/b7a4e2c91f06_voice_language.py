"""A restaurant declares which language its diners speak into a voice note.

Revision ID: b7a4e2c91f06
Revises: d51a9c73e604
Create Date: 2026-09-14

HAND-WRITTEN, per README §56.

⚠️ **THIS EXISTS BECAUSE NO ONE DEEPGRAM REQUEST UNDERSTANDS BOTH TELUGU AND
HINDI, AND NO AMOUNT OF CONFIGURATION CHANGES THAT.** The constraint is the
vendor's, verified against their documentation rather than assumed:

    language=multi        English, Spanish, French, German, HINDI, Russian,
                          Portuguese, Japanese, Italian, Dutch — no Telugu
    language=te           Telugu, and nothing else
    detect_language=true  35 languages — Telugu is not one of them

So `multi` — what production has always sent — has meant Hindi works and every
Telugu voice note fails the `voice_min_confidence` gate and comes back as
`unclear_audio`. That reads to a diner as "the bot cannot hear me", not as an
unsupported language, which is why it was invisible.

`voice_language` is the FIRST request, not the only one. `app/chat/voice.py`
retries with the other setting when the first comes back under confidence, so
both languages work everywhere. What this column buys is that the common case
for a given restaurant costs ONE billable Deepgram request instead of two: a
Hyderabad kitchen sets `te` and pays double only on the rarer Hindi note, and a
kitchen outside the Telugu belt leaves it NULL and pays double only on Telugu.

⚠️ NULL IS A REAL VALUE AND MEANS "USE `DEEPGRAM_LANGUAGE`". It is not a
missing setting to be backfilled — a restaurant that has never thought about
this should follow the deployment default, and that default moving should move
them with it. Backfilling `multi` here would pin every existing restaurant to
today's answer forever.
"""

from alembic import op
import sqlalchemy as sa

revision = "b7a4e2c91f06"
down_revision = "d51a9c73e604"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "restaurants",
        sa.Column("voice_language", sa.String(length=8), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("restaurants", "voice_language")
