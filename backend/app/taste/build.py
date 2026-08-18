"""Seed the vocabulary and map every restaurant's menu into it.

    python -m app.taste.build            # seed nodes + map all restaurants
    python -m app.taste.build --embed    # ...and build concept embeddings

Idempotent, and safe to re-run after editing `vocabulary.py` — which is the
point, because that file is expected to grow. Nodes are upserted by key, edges
are rebuilt per restaurant.

Running this is a PREREQUISITE for anything else in the feature to do work: a
diner's order can only become taste edges if the dishes have been mapped first.
Nothing breaks without it — an unmapped restaurant produces no edges and no
profile, which is the same "no data, normal path" outcome a brand-new diner
gets — but nothing happens either.
"""

from __future__ import annotations

import asyncio
import logging
import sys

from sqlalchemy import select

from app.core.db import SessionLocal
from app.models.restaurant import Restaurant
from app.models.taste import TasteNode, TasteNodeEdge
from app.taste.mapper import MenuTasteMapper
from app.taste.vocabulary import IMPLICATIONS, VOCABULARY

log = logging.getLogger("nokvo.taste.build")


async def seed_nodes(db) -> tuple[int, int]:
    """Upsert the vocabulary and its concept edges. Returns (nodes, edges).

    Upsert rather than replace: `taste_nodes.key` is referenced by every diner
    edge, so deleting a node to recreate it would cascade away real preference
    data. Renaming a label is safe; removing a key needs a migration.
    """
    existing = {
        row.key: row for row in (await db.execute(select(TasteNode))).scalars().all()
    }
    added = 0
    for node in VOCABULARY.values():
        current = existing.get(node.key)
        if current is None:
            db.add(
                TasteNode(
                    key=node.key,
                    node_type=node.node_type,
                    label=node.label,
                )
            )
            added += 1
        else:
            current.node_type = node.node_type
            current.label = node.label
    await db.flush()

    known = {
        (e.source_key, e.target_key, e.relation)
        for e in (await db.execute(select(TasteNodeEdge))).scalars().all()
    }
    edges = 0
    for source, target, relation, weight in IMPLICATIONS:
        if (source, target, relation) in known:
            continue
        db.add(
            TasteNodeEdge(
                source_key=source,
                target_key=target,
                relation=relation,
                weight=weight,
            )
        )
        edges += 1

    await db.commit()
    return added, edges


async def map_all_menus(db) -> dict[str, int]:
    """Rebuild the menu mapping for every restaurant. Per-tenant, one at a time."""
    restaurants = (await db.execute(select(Restaurant))).scalars().all()
    mapper = MenuTasteMapper(db)
    out: dict[str, int] = {}
    for restaurant in restaurants:
        out[restaurant.slug] = await mapper.map_restaurant(restaurant.id)
    return out


async def embed_nodes(db) -> int:
    """Give each node a concept embedding, for cross-restaurant dish matching.

    Optional and network-dependent, which is why it is a flag rather than part
    of the default run: the exact and alias paths in `vocabulary.resolve()`
    cover the common case, and the embeddings only add reach for dish names
    nobody has aliased yet. Reuses the router's `AzureEmbedder` rather than
    introducing a second embeddings client.
    """
    from app.router.classifiers.embedding import AzureEmbedder, EmbeddingUnavailable
    import os

    endpoint = os.environ.get("AZURE_AI_ENDPOINT", "")
    api_key = os.environ.get("AZURE_AI_API_KEY", "")
    if not endpoint or not api_key:
        raise EmbeddingUnavailable("AZURE_AI_ENDPOINT / AZURE_AI_API_KEY are unset")

    rows = (
        (await db.execute(select(TasteNode).where(TasteNode.embedding.is_(None))))
        .scalars()
        .all()
    )
    if not rows:
        return 0

    embedder = AzureEmbedder(endpoint, api_key, "text-embedding-3-small", "2024-10-21")
    # The key alone embeds poorly — "veg" and "mild" carry little on their own.
    # Embedding "<label> (<family>) food" gives the model the sense we mean.
    texts = [f"{n.label} ({n.node_type.value.replace('_', ' ')}) food" for n in rows]
    vectors = await embedder.embed(texts)
    for node, vector in zip(rows, vectors):
        node.embedding = [float(v) for v in vector]
    await db.commit()
    return len(rows)


async def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s %(message)s")
    want_embeddings = "--embed" in sys.argv

    async with SessionLocal() as db:
        nodes, edges = await seed_nodes(db)
        print(f"vocabulary: {len(VOCABULARY)} nodes ({nodes} new), {edges} new concept edges")

        mapped = await map_all_menus(db)
        if not mapped:
            print("no restaurants found — nothing to map")
        for slug, count in mapped.items():
            print(f"  {slug}: {count} menu taste edges")

        if want_embeddings:
            embedded = await embed_nodes(db)
            print(f"embedded {embedded} nodes")
        else:
            print("(skipping embeddings; pass --embed to build them)")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
