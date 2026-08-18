"""Embedding tier — a conservative CACHE, not the intent authority.

Role inverted 2026-08-17. The 1500-case benchmark showed this tier answering
85.2% of traffic at 45% unseen accuracy: it was doing exemplar retrieval and
calling it intent classification. Similarity is not intent.

It now answers only when ALL of these hold:
  * similarity >= min_similarity (0.95) — near-identical phrasing
  * margin over the runner-up intent >= min_margin
  * the matched intent is not high-risk (cart/price/availability/cancellation)
  * the detected language matches the matched exemplar's language

Anything else returns None and the LLM decides. Below the abstain floor it
returns None emphatically — that abstention is what makes `unknown` reachable
at all, which it was not before (0 of 1500 predictions).

Original notes on the kNN maths follow, unchanged.

Vectors live in Postgres (`exemplar_vectors`, pgvector) and the kNN runs there
via the `<=>` cosine operator. Previously this was a numpy matrix cached to a
`.npz` file, which meant re-embedding all 389 exemplars on every container cold
start and a duplicate copy in each replica's memory.

Why kNN rather than one centroid per intent: intents here are genuinely
multi-modal. `item_price` covers "how much is X", "biryani ka price kya hai"
and "biryani entha" — averaging those lands between the languages and matches
none of them well. Nearest-neighbour keeps every phrasing addressable.

Confidence blends absolute similarity with the margin over the best *rival*
intent — but only when that rival routes somewhere else. Being torn between
`ingredient_question` and `dietary_question` carries no routing risk, since
both are phi-4-mini, and docking confidence for it used to push correct simple
intents onto deepseek. Confidence here means routing certainty, not intent
certainty.
"""

from __future__ import annotations

import hashlib
import logging
import os

import httpx
import numpy as np
from sqlalchemy import text as sql_text

from app.core.db import SessionLocal
from app.router.config import get_config
from app.router.exemplars import all_exemplars
from app.router.schemas import Classification, IntentSignal
from app.router.taxonomy import Intent

log = logging.getLogger("nokvo.router.embedding")


class EmbeddingUnavailable(RuntimeError):
    pass


def exemplar_fingerprint(pairs: list[tuple[str, Intent]], deployment: str) -> str:
    """Identifies an exemplar set + embedding model combination.

    Stored on every row. Changing either invalidates the whole index at once,
    so a stale vector can never be served against new labels.
    """
    h = hashlib.sha256()
    h.update(deployment.encode())
    for text, intent in pairs:
        h.update(text.encode())
        h.update(intent.value.encode())
    return h.hexdigest()[:16]


class AzureEmbedder:
    """Thin Azure OpenAI embeddings client.

    Deliberately not the `openai` SDK: one endpoint, one call shape, and the
    router should not drag a large dependency into every service importing it.
    """

    def __init__(
        self,
        endpoint: str,
        api_key: str,
        deployment: str,
        api_version: str,
        timeout: float = 10.0,
    ) -> None:
        self._url = (
            f"{endpoint.rstrip('/')}/openai/deployments/{deployment}"
            f"/embeddings?api-version={api_version}"
        )
        self._headers = {"api-key": api_key, "Content-Type": "application/json"}
        self._timeout = timeout

    async def embed(self, texts: list[str]) -> np.ndarray:
        if not texts:
            return np.zeros((0, 0), dtype=np.float32)

        async with httpx.AsyncClient(timeout=self._timeout) as client:
            response = await client.post(
                self._url, headers=self._headers, json={"input": texts}
            )
            if response.status_code != 200:
                raise EmbeddingUnavailable(
                    f"embeddings HTTP {response.status_code}: {response.text[:200]}"
                )
            payload = response.json()

        # Azure may return items out of order; `index` is authoritative.
        ordered = sorted(payload["data"], key=lambda d: d["index"])
        vectors = np.asarray([d["embedding"] for d in ordered], dtype=np.float32)
        return _l2_normalize(vectors)


def _l2_normalize(matrix: np.ndarray) -> np.ndarray:
    """Unit-length rows, so cosine distance and dot product agree."""
    norms = np.linalg.norm(matrix, axis=1, keepdims=True)
    return matrix / np.maximum(norms, 1e-12)


# Top-k nearest *exemplars*, then the best similarity per intent among them.
#
# Deliberately not `DISTINCT ON (intent)` across the whole table: that would
# give every intent its best neighbour and change what "runner-up" means,
# shifting the confidence distribution the thresholds are tuned against. This
# reproduces the previous numpy behaviour exactly.
_KNN_SQL = sql_text(
    """
    WITH nearest AS (
        SELECT intent, 1 - (embedding <=> (:query)::vector) AS similarity
        FROM exemplar_vectors
        WHERE fingerprint = :fingerprint
        ORDER BY embedding <=> (:query)::vector
        LIMIT :k
    )
    SELECT intent, MAX(similarity) AS similarity
    FROM nearest
    GROUP BY intent
    ORDER BY similarity DESC
    """
)


class EmbeddingClassifier:
    name = "embedding"

    def __init__(self, embedder: AzureEmbedder | None = None) -> None:
        cfg = get_config()
        self._config = cfg
        settings = cfg.classifier.get("embedding", {})
        cache = cfg.classifier.get("embedding_cache", {})
        self._min_similarity = float(cache.get("min_similarity", 0.95))
        self._min_margin = float(cache.get("min_margin", 0.08))
        self._require_language_match = bool(cache.get("require_language_match", True))
        self._high_risk = set(cache.get("high_risk_intents", []))
        self._llm_required = set(cfg.llm_required())
        self._abstain_floor = float(
            cfg.classifier.get("abstain", {}).get("embedding_similarity_floor", 0.80)
        )
        self._top_k = int(settings.get("top_k", 5))
        self._margin_weight = float(settings.get("margin_weight", 0.5))
        self._deployment = str(settings.get("deployment", "text-embedding-3-small"))
        self._api_version = str(settings.get("api_version", "2024-10-21"))
        self._embedder = embedder
        self._fingerprint = exemplar_fingerprint(all_exemplars(), self._deployment)

    def _resolve_embedder(self) -> AzureEmbedder:
        if self._embedder is not None:
            return self._embedder

        endpoint = os.environ.get("AZURE_AI_ENDPOINT", "")
        api_key = os.environ.get("AZURE_AI_API_KEY", "")
        if not endpoint or not api_key:
            raise EmbeddingUnavailable(
                "AZURE_AI_ENDPOINT / AZURE_AI_API_KEY are unset — "
                "embedding tier disabled"
            )
        self._embedder = AzureEmbedder(
            endpoint, api_key, self._deployment, self._api_version
        )
        return self._embedder

    async def classify(self, text: str, language: str) -> Classification | None:
        embedder = self._resolve_embedder()
        query = (await embedder.embed([text]))[0]

        async with SessionLocal() as db:
            rows = (
                await db.execute(
                    _KNN_SQL,
                    {
                        # pgvector accepts the literal '[a,b,c]' form.
                        "query": "[" + ",".join(f"{v:.7f}" for v in query) + "]",
                        "fingerprint": self._fingerprint,
                        "k": max(self._top_k, 1),
                    },
                )
            ).all()

        if not rows:
            # Empty means the index has not been built for this exemplar set.
            # A hard error rather than a silent decline: quietly running with
            # no semantic tier is exactly the failure worth being loud about.
            raise EmbeddingUnavailable(
                f"no exemplar_vectors rows for fingerprint {self._fingerprint} — "
                "run `python -m app.router.build_index`"
            )

        ranked = [(Intent(r.intent), float(r.similarity)) for r in rows]
        top_intent, top_score = ranked[0]
        margin = top_score - (ranked[1][1] if len(ranked) > 1 else 0.0)

        # ---- ABSTAIN. Returning the nearest neighbour regardless of distance
        # is what made `unknown` unreachable. Below the floor this tier has no
        # opinion, and says so.
        if top_score < self._abstain_floor:
            log.debug(
                "embedding abstains: top similarity %.3f < floor %.2f",
                top_score, self._abstain_floor,
            )
            return None

        # ---- CACHE GATE. Every condition must hold, or the LLM decides.
        blocked = self._high_risk | self._llm_required
        if top_intent.value in blocked:
            return None
        if top_score < self._min_similarity or margin < self._min_margin:
            return None
        if self._require_language_match and not self._language_matches(
            language, top_intent
        ):
            return None
        rival_intent = ranked[1][0] if len(ranked) > 1 else None
        rival_score = ranked[1][1] if len(ranked) > 1 else 0.0

        same_destination = rival_intent is not None and (
            self._config.model_for_intent(top_intent)
            == self._config.model_for_intent(rival_intent)
        )
        confidence = self._confidence(
            top_score, rival_score, ignore_margin=same_destination
        )

        runner_up = (
            IntentSignal(intent=rival_intent, confidence=_clamp(rival_score))
            if rival_intent is not None
            else None
        )
        # A cache hit is near-identical phrasing to a human-labelled exemplar,
        # so it reports high confidence — but never 1.0.

        return Classification(
            intent=top_intent,
            confidence=confidence,
            source="embedding",
            intents=[top_intent],
            constraint_count=0,  # filled in by the service from surface features
            language=language,
            runner_up=runner_up,
        )

    def _confidence(
        self, top: float, rival: float, ignore_margin: bool = False
    ) -> float:
        """Blend absolute similarity with the margin over the next intent.

        Cosine similarities from these models bunch in roughly 0.25–0.95, so
        the raw value is rescaled before blending — otherwise everything looks
        mid-confidence and the escalation band fires constantly.
        """
        scaled_top = _clamp((top - 0.25) / 0.55)
        if ignore_margin:
            return round(scaled_top, 4)

        margin = _clamp((top - rival) / 0.18)
        blended = (1.0 - self._margin_weight) * scaled_top + self._margin_weight * margin
        return round(_clamp(blended), 4)


    def _language_matches(self, language: str, intent: Intent) -> bool:
        """Does this intent have an exemplar in the caller's language?

        Guards against a Telugu message matching an English exemplar on shared
        tokens ("biryani", "add") and inheriting a confident English label.
        """
        from app.router.exemplars import EXEMPLARS
        from app.router.normalize import detect_language

        if language in ("und", ""):
            return True
        return any(
            detect_language(text) == language for text in EXEMPLARS.get(intent, [])
        )


def _clamp(value: float) -> float:
    return max(0.0, min(1.0, float(value)))
