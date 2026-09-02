"""One model call, for the bill and the latency graph.

⚠️ NO MESSAGE CONTENT, EVER. Not the prompt, not the reply, not a truncated
sample of either. Everything this table is for — what the models cost, which
intents are expensive, whether the 429 fallback is firing — is answerable from
counts and durations, and none of it needs the words. On `/dine` those words are
a diner's food preferences and sometimes, despite the prompt forbidding it,
their address. A table that held them would be a second copy of exactly what
§33 and `app/api/history.py` spend their effort protecting.

⚠️ AND IT IS DELIBERATELY NOT A FOREIGN KEY TO ANY DINER. There is no `wa_id`
column and no session id. Cost analysis works fine over `(model, intent, day)`;
attributing spend to a named person is a different product with different
consent, and the column that would enable it is simply absent.

Rows are written on the response path but never block it — a failure to record
a call must not fail the call, which is `_issue_invoice`'s rule from §65.
"""

from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import Boolean, DateTime, Float, ForeignKey, Index, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base


class LLMCall(Base):
    __tablename__ = "llm_calls"

    __table_args__ = (
        # The two questions this table exists to answer, in the order it is
        # asked them: "what did today cost, by model" and "what is slow".
        Index("ix_llm_calls_created_model", "created_at", "model"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC), index=True
    )

    #: The model that actually answered, which differs from the one routed to
    #: whenever a 429 forced a fallback.
    model: Mapped[str] = mapped_column(String(64))
    deployment: Mapped[str] = mapped_column(String(64))

    #: What the router decided, so spend can be attributed to a KIND of
    #: question rather than only to a model.
    intent: Mapped[str | None] = mapped_column(String(48))
    #: Which router tier decided it — embedding, llm, or the floor.
    source: Mapped[str | None] = mapped_column(String(24))

    #: Already measured by `RoutingDecision.latency_ms`; carried rather than
    #: re-measured so the two can never disagree.
    router_latency_ms: Mapped[float | None] = mapped_column(Float)
    completion_latency_ms: Mapped[float | None] = mapped_column(Float)

    #: ⚠️ NULL WHEN THE PROVIDER DID NOT SEND USAGE, which is what every call
    #: before `stream_options` looked like. Null is "not reported", never zero —
    #: summing zeros would quietly understate a month's spend.
    prompt_tokens: Mapped[int | None] = mapped_column(Integer)
    completion_tokens: Mapped[int | None] = mapped_column(Integer)

    status: Mapped[str] = mapped_column(String(16), default="ok")
    #: True when a 429 pushed this turn up a tier. The dispatcher already
    #: detects it and, until now, only logged it.
    fell_back: Mapped[bool] = mapped_column(Boolean, default=False)

    #: Nullable, and usually null: `/dine` has no tenant at all. ON DELETE SET
    #: NULL so cost history outlives a restaurant leaving the platform.
    restaurant_id: Mapped[int | None] = mapped_column(
        ForeignKey("restaurants.id", ondelete="SET NULL"), index=True
    )
