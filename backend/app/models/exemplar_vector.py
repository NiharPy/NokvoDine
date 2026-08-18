"""Persisted exemplar embeddings for the router's semantic tier.

Replaces the `.npz` file cache. Container Apps replaces its filesystem on every
deploy, so a disk cache meant re-embedding all 389 exemplars on each cold start
and holding a duplicate copy in every replica's memory.

`fingerprint` is a hash of the exemplar set plus the embedding deployment. It
is what makes a stale index impossible: editing `exemplars.py` changes the hash,
rows under the old hash stop being read, and the build command deletes them.
Nothing here is ever updated in place.
"""

from __future__ import annotations

from datetime import UTC, datetime

from pgvector.sqlalchemy import Vector
from sqlalchemy import DateTime, Index, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base

# text-embedding-3-small. Changing the embedding model changes this and the
# fingerprint, which is why the column is not dimension-agnostic.
EMBEDDING_DIM = 1536


class ExemplarVector(Base):
    __tablename__ = "exemplar_vectors"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    fingerprint: Mapped[str] = mapped_column(String(32), index=True)
    intent: Mapped[str] = mapped_column(String(64), index=True)
    # Kept so a bad neighbour can be traced back to the phrasing that caused it.
    text: Mapped[str] = mapped_column(Text)
    embedding: Mapped[list[float]] = mapped_column(Vector(EMBEDDING_DIM))

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC)
    )

    __table_args__ = (
        # HNSW with cosine ops, matching the `<=>` operator the query uses.
        # pg_diskann is allow-listed and better past ~100k rows; 389 does not
        # need it. Revisit when the exemplar set grows an order of magnitude.
        Index(
            "ix_exemplar_vectors_embedding_hnsw",
            "embedding",
            postgresql_using="hnsw",
            postgresql_ops={"embedding": "vector_cosine_ops"},
        ),
    )
