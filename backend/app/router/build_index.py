"""Populate `exemplar_vectors` for the current exemplar set.

    .venv/bin/python -m app.router.build_index          # build if missing
    .venv/bin/python -m app.router.build_index --prune  # also drop old fingerprints

Idempotent: if rows already exist for the current fingerprint it makes zero
embedding calls. Safe to run on every deploy — that is the point, since the
router should never embed its own exemplars during a cold start.

Editing `exemplars.py` changes the fingerprint, so the next run builds a fresh
set and the old rows are simply ignored until pruned. Build-then-switch rather
than update-in-place, so a half-finished build can never serve traffic.
"""

from __future__ import annotations

import argparse
import asyncio
import os
import sys

from sqlalchemy import delete, func, select

from app.core.db import SessionLocal
from app.models import ExemplarVector
from app.router.classifiers.embedding import (
    AzureEmbedder,
    EmbeddingUnavailable,
    exemplar_fingerprint,
)
from app.router.config import get_config
from app.router.exemplars import all_exemplars

BATCH = 96


async def build(prune: bool = False) -> int:
    cfg = get_config()
    settings = cfg.classifier.get("embedding", {})
    deployment = str(settings.get("deployment", "text-embedding-3-small"))
    api_version = str(settings.get("api_version", "2024-10-21"))

    pairs = all_exemplars()
    fingerprint = exemplar_fingerprint(pairs, deployment)
    print(f"exemplars: {len(pairs)}  fingerprint: {fingerprint}")

    async with SessionLocal() as db:
        existing = (
            await db.execute(
                select(func.count(ExemplarVector.id)).where(
                    ExemplarVector.fingerprint == fingerprint
                )
            )
        ).scalar_one()

        if existing == len(pairs):
            print(f"  already built ({existing} rows) — no embedding calls made")
        else:
            if existing:
                # A partial build from an interrupted run. Start clean rather
                # than trying to work out which rows are missing.
                print(f"  found {existing} partial rows, rebuilding")
                await db.execute(
                    delete(ExemplarVector).where(
                        ExemplarVector.fingerprint == fingerprint
                    )
                )
                await db.commit()

            endpoint = os.environ.get("AZURE_AI_ENDPOINT", "")
            api_key = os.environ.get("AZURE_AI_API_KEY", "")
            if not endpoint or not api_key:
                raise EmbeddingUnavailable(
                    "AZURE_AI_ENDPOINT / AZURE_AI_API_KEY must be set to build"
                )

            embedder = AzureEmbedder(endpoint, api_key, deployment, api_version)
            texts = [t for t, _ in pairs]

            for start in range(0, len(texts), BATCH):
                chunk = texts[start : start + BATCH]
                vectors = await embedder.embed(chunk)
                for offset, vector in enumerate(vectors):
                    text, intent = pairs[start + offset]
                    db.add(
                        ExemplarVector(
                            fingerprint=fingerprint,
                            intent=intent.value,
                            text=text,
                            embedding=vector.tolist(),
                        )
                    )
                print(f"  embedded {min(start + BATCH, len(texts))}/{len(texts)}")

            await db.commit()
            print(f"  built {len(pairs)} rows")

        if prune:
            removed = (
                await db.execute(
                    delete(ExemplarVector).where(
                        ExemplarVector.fingerprint != fingerprint
                    )
                )
            ).rowcount
            await db.commit()
            if removed:
                print(f"  pruned {removed} row(s) from older fingerprints")

        total = (await db.execute(select(func.count(ExemplarVector.id)))).scalar_one()
        print(f"  table now holds {total} row(s)")

    return 0


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--prune", action="store_true", help="delete rows from older fingerprints"
    )
    args = parser.parse_args()
    return asyncio.run(build(prune=args.prune))


if __name__ == "__main__":
    sys.exit(main())
