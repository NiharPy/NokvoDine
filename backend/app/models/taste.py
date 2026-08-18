"""The taste knowledge graph: typed nodes, typed edges, and the signal log.

A knowledge graph is a data model, not a product category. What makes this one
is that entities and relationships are explicit and traversable — a diner's
preference is an edge to a *concept*, and a restaurant's dish is an edge to the
same concept, so a taste learned at one restaurant lands on another's menu
without either restaurant's rows ever being read by the other.

    Diner --PREFERS/AVOIDS--> TasteNode <--EXPRESSES-- MenuItem
                                  |
                              RELATED_TO
                                  v
                              TasteNode

Postgres rather than a graph database, because this traversal is two hops and
belongs in the same transaction as everything else. `taste_nodes.key` is a
stable string primary key precisely so that changing that decision later is a
dump rather than an id-mapping exercise.

THE PRIVACY PROPERTY IS STRUCTURAL, NOT PROCEDURAL.

`DinerTasteEdge` carries `source_restaurant_id`, one row per restaurant that
contributed evidence. That is what lets the read path enforce consent as a WHERE
clause instead of as a rule someone has to remember: without consent the query
filters to the calling restaurant and *cannot* return another tenant's evidence.
It is also what makes per-restaurant erasure and audit possible at all.
"""

from __future__ import annotations

import enum
import uuid
from datetime import UTC, datetime

from sqlalchemy import (
    DateTime,
    Enum,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base, JSONColumn, VectorColumn
from app.models.exemplar_vector import EMBEDDING_DIM
from app.models.outbox import GUID


def _now() -> datetime:
    return datetime.now(UTC)


class NodeType(str, enum.Enum):
    """What kind of thing a taste node is.

    The type is load-bearing, not decoration: `allergen` and `diet` are read
    with different rules from `attribute` (see `app/taste/graph.py`), and an
    allergen node may only ever suppress a candidate, never support a claim.
    """

    cuisine = "cuisine"
    dish_concept = "dish_concept"
    ingredient = "ingredient"
    attribute = "attribute"
    diet = "diet"
    spice_level = "spice_level"
    allergen = "allergen"
    price_band = "price_band"


class Polarity(str, enum.Enum):
    likes = "likes"
    avoids = "avoids"


class TasteNode(Base):
    """A concept in the shared vocabulary. Never per-restaurant."""

    __tablename__ = "taste_nodes"

    # A stable, human-readable key ("paneer", "hyderabadi", "veg") and the
    # primary key. Deliberately not a surrogate integer: edges stay readable in
    # a psql session, a dump is portable to another engine as-is, and two
    # deployments of the same vocabulary agree without a mapping table.
    key: Mapped[str] = mapped_column(String(64), primary_key=True)

    node_type: Mapped[NodeType] = mapped_column(
        Enum(NodeType, name="taste_node_type", native_enum=False), index=True
    )
    # What a diner would actually be shown ("mild", "creamy"). Separate from the
    # key so the key can stay stable while the wording is tuned.
    label: Mapped[str] = mapped_column(String(80))

    # Concept similarity for dish names that differ between restaurants
    # ("Hyderabadi Dum Biryani" vs "Chicken Biryani"). Nullable: the vocabulary
    # is usable before the embeddings are built, and the mapper falls back to
    # exact and alias matching, which covers the common case.
    embedding: Mapped[list[float] | None] = mapped_column(
        VectorColumn(EMBEDDING_DIM), nullable=True
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_now
    )

    __table_args__ = (
        Index(
            "ix_taste_nodes_embedding_hnsw",
            "embedding",
            postgresql_using="hnsw",
            postgresql_ops={"embedding": "vector_cosine_ops"},
        ),
    )


class TasteNodeEdge(Base):
    """Concept to concept — `paneer` implies `veg`, `biryani` relates to `rice`.

    This is the relational tissue the user asked for: it is what lets a
    preference expressed one way surface a dish described another way. Weighted
    and directed, because implication is not symmetric — paneer implies
    vegetarian, vegetarian does not imply paneer.
    """

    __tablename__ = "taste_node_edges"
    __table_args__ = (
        UniqueConstraint(
            "source_key", "target_key", "relation", name="uq_taste_node_edge"
        ),
        Index("ix_taste_node_edges_source", "source_key"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    source_key: Mapped[str] = mapped_column(
        ForeignKey("taste_nodes.key", ondelete="CASCADE")
    )
    target_key: Mapped[str] = mapped_column(
        ForeignKey("taste_nodes.key", ondelete="CASCADE")
    )
    # "implies" (paneer -> veg), "related_to" (biryani <-> rice).
    relation: Mapped[str] = mapped_column(String(24), default="related_to")
    weight: Mapped[float] = mapped_column(Float, default=1.0)


class DinerTasteEdge(Base):
    """A diner's preference for one concept, from one restaurant's evidence.

    ONE ROW PER (diner, node, polarity, source restaurant). Not one row per
    (diner, node): collapsing the source away would destroy the provenance that
    consent enforcement, per-restaurant erasure and audit all depend on, and it
    would make "evidence from three different restaurants" indistinguishable
    from "the same thing said three times in one conversation". The read path
    sums across rows.

    `weight` accumulates raw signal strength and `last_observed_at` is refreshed
    on every new piece of evidence. Decay is applied at READ time
    (`app/taste/graph.py`), so there is no batch job to run and no stored value
    that goes stale between runs.
    """

    __tablename__ = "diner_taste_edges"
    __table_args__ = (
        UniqueConstraint(
            "diner_id",
            "node_key",
            "polarity",
            "source_restaurant_id",
            name="uq_diner_taste_edge",
        ),
        # The profile read: everything for one diner, newest evidence first.
        Index("ix_diner_taste_edges_diner", "diner_id", "last_observed_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    diner_id: Mapped[int] = mapped_column(
        ForeignKey("diners.id", ondelete="CASCADE"), index=True
    )
    node_key: Mapped[str] = mapped_column(
        ForeignKey("taste_nodes.key", ondelete="CASCADE"), index=True
    )
    polarity: Mapped[Polarity] = mapped_column(
        Enum(Polarity, name="taste_polarity", native_enum=False)
    )

    # Which restaurant's conversation produced this. NEVER exposed through the
    # profile API — it exists so the read query can filter by consent, and so a
    # restaurant leaving the platform can have its contributions removed.
    source_restaurant_id: Mapped[int | None] = mapped_column(
        ForeignKey("restaurants.id", ondelete="CASCADE"), index=True
    )

    weight: Mapped[float] = mapped_column(Float, default=0.0)
    evidence_count: Mapped[int] = mapped_column(Integer, default=0)
    # True when the diner SAID it rather than it being inferred from behaviour.
    # A stated dietary restriction is trusted from a single mention; an inferred
    # one is not (see MIN_EVIDENCE in app/taste/graph.py).
    stated: Mapped[bool] = mapped_column(default=False)

    first_observed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_now
    )
    last_observed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_now
    )


class MenuItemTasteEdge(Base):
    """A restaurant's dish expressed in the shared vocabulary.

    The transfer mechanism, and the reason nothing leaks: each restaurant maps
    its OWN dishes into the shared concepts, so scoring a diner against this
    restaurant's menu reads only this restaurant's rows. A preference formed
    elsewhere arrives as a concept, never as another tenant's dish.
    """

    __tablename__ = "menu_item_taste_edges"
    __table_args__ = (
        UniqueConstraint("menu_item_id", "node_key", name="uq_menu_item_taste_edge"),
        # Scoring reads every edge for one restaurant's menu at once.
        Index("ix_menu_item_taste_edges_restaurant", "restaurant_id", "node_key"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    menu_item_id: Mapped[int] = mapped_column(
        ForeignKey("menu_items.id", ondelete="CASCADE"), index=True
    )
    # Denormalised so tenant scoping never has to join through menu_items — the
    # same reasoning as `menu_items.restaurant_id` itself.
    restaurant_id: Mapped[int] = mapped_column(
        ForeignKey("restaurants.id", ondelete="CASCADE"), index=True
    )
    node_key: Mapped[str] = mapped_column(
        ForeignKey("taste_nodes.key", ondelete="CASCADE"), index=True
    )
    weight: Mapped[float] = mapped_column(Float, default=1.0)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_now
    )


class SignalStatus(str, enum.Enum):
    pending = "pending"
    processed = "processed"
    # Give-up state. Kept, never deleted — see the class docstring.
    failed = "failed"
    # Understood, and deliberately produced no edge (nothing in the vocabulary
    # matched). Distinct from `failed` so a persistently empty extractor is
    # visible as itself rather than as an error rate.
    empty = "empty"


class PreferenceSignal(Base):
    """The append-only log of everything that could imply a preference.

    NOT a work queue. Rows are marked processed; they are never deleted.

    `diner_taste_edges` stores a collapsed weight and count, and a sum cannot be
    un-summed. Discarding the individual events after projection would mean the
    extractor could never be re-run when it improves, a mis-tuned weight could
    never be corrected retroactively, and the collaborative-filtering phase
    would start with no history to train on. Retention is the single decision
    here that would be unrecoverable if skipped.

    The envelope mirrors `OutboxEvent.envelope()` exactly. This log is a table
    rather than an Event Hubs topic today — the live relay keys partitions by
    `restaurant_id` and its advisory lock casts that key to int4, so a
    diner-partitioned topic would mean surgery on a working ordering path — and
    matching the envelope now means promoting it later is a publisher swap.
    """

    __tablename__ = "preference_signals"
    __table_args__ = (
        UniqueConstraint("event_id", name="uq_preference_signal_event_id"),
        # The projector's hot query: oldest pending first. Partial so it stays
        # small as processed rows accumulate — and they accumulate by design.
        Index(
            "ix_preference_signals_pending",
            "status",
            "id",
            postgresql_where=text("status = 'pending'"),
            sqlite_where=text("status = 'pending'"),
        ),
        # Erasure and the Phase 2 backfill both read one diner's whole history.
        Index("ix_preference_signals_diner", "diner_wa_id", "occurred_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)

    # Dedup key, generated before commit so it is known to the writer. Same
    # contract as the outbox: at-least-once delivery, uniqueness refuses the
    # second application rather than a check-then-act in application code.
    event_id: Mapped[uuid.UUID] = mapped_column(GUID(), default=uuid.uuid4)

    # "signal.order_placed", "signal.stated_preference", "signal.cart_added",
    # "signal.cart_removed".
    event_type: Mapped[str] = mapped_column(String(64), index=True)
    schema_version: Mapped[int] = mapped_column(Integer, default=1)

    # The aggregate. A diner, not a restaurant — this stream is about a person.
    diner_wa_id: Mapped[str] = mapped_column(String(32))

    # Provenance. Nullable so a signal survives its restaurant being deleted
    # long enough to be audited, rather than vanishing with it.
    restaurant_id: Mapped[int | None] = mapped_column(
        ForeignKey("restaurants.id", ondelete="SET NULL"), index=True
    )

    payload: Mapped[dict] = mapped_column(JSONColumn, default=dict)

    status: Mapped[SignalStatus] = mapped_column(
        Enum(SignalStatus, name="preference_signal_status", native_enum=False),
        default=SignalStatus.pending,
        index=True,
    )
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    last_error: Mapped[str | None] = mapped_column(Text)

    occurred_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_now
    )
    processed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    def envelope(self) -> dict:
        """The wire format, identical in shape to `OutboxEvent.envelope()`.

        Pinned by a test. When this log is promoted to a real topic, consumers
        written against the order stream will already parse it.
        """
        return {
            "event_id": str(self.event_id),
            "event_type": self.event_type,
            "schema_version": self.schema_version,
            "occurred_at": self.occurred_at.isoformat(),
            "restaurant_id": self.restaurant_id,
            "aggregate_type": "diner",
            "aggregate_id": self.diner_wa_id,
            "payload": self.payload,
        }

    @property
    def partition_key(self) -> str:
        """Keyed by diner, so one person's signals stay in order.

        Different from the outbox's restaurant key on purpose: "I'm vegetarian"
        followed by "actually I eat chicken now" must not be reordered, and
        those two facts have no restaurant in common.
        """
        return self.diner_wa_id
