"""Reading tastes out of what a diner actually said.

The only component here that uses a model, and the one most tightly fenced.

WHAT MAKES THIS SAFE IS NOT THE PROMPT

The prompt lists the vocabulary and asks for strict JSON, and it will sometimes
be ignored — the same run-to-run variance measured on the classifier (19% of
labels change between identical runs) applies here too. So compliance is not
trusted, it is *filtered*: every proposed key goes through
`vocabulary.resolve()` in `PreferenceProjector._apply_stated`, and anything
outside the closed vocabulary is dropped. A hallucinated concept produces no
edge rather than a wrong one, which is the same structural move
`app/cart/commands.py` makes for prices and menu ids.

Two further limits, both deliberate:

**Allergies are never inferred.** An LLM reading "I had a bad reaction to that
prawn curry" must not write an allergen node — that would be the graph forming a
medical belief from a sentence. Allergen keys are stripped from the extractor's
output entirely; only `AVOIDS` survives, which suppresses candidates without
ever asserting anything. See `app/taste/graph.py` rule 2.

**It never runs on the reply path.** `PreferenceProjector` calls this off a
queue, so a diner never waits for it and a model outage costs nothing but a
delayed edge.
"""

from __future__ import annotations

import json
import logging
import re

from app.chat.dispatcher import DispatchError, Dispatcher
from app.router.schemas import RoutingDecision
from app.router.taxonomy import Complexity, Intent
from app.taste.vocabulary import ALLERGEN_KEYS, VOCABULARY, resolve

log = logging.getLogger("nokvo.taste.extract")

# Bounded output. A single WhatsApp message does not contain eight preferences,
# and a model that returns eight is confabulating rather than reading.
MAX_NODES = 5

# Below this the model is guessing, and a durable belief about a person is not
# worth a guess.
MIN_CONFIDENCE = 0.6


def _vocabulary_prompt() -> str:
    """The allowed keys, grouped by family, for the prompt.

    Generated from `VOCABULARY` rather than written out by hand, so the file
    that defines the vocabulary is the only place it is defined — the same
    reason `llm.py` builds its intent definitions from `_GROUPS`.
    """
    by_type: dict[str, list[str]] = {}
    for node in VOCABULARY.values():
        if node.key in ALLERGEN_KEYS:
            continue  # never offered; see the module docstring
        by_type.setdefault(node.node_type.value, []).append(node.key)
    return "\n".join(
        f"  {family}: {', '.join(sorted(keys))}"
        for family, keys in sorted(by_type.items())
    )


SYSTEM_PROMPT = """You extract food preferences from one message a diner sent a
restaurant on WhatsApp.

Return ONLY a JSON array. No prose, no markdown fence. Each element:
  {"node": "<key from the list below>", "polarity": "likes" or "avoids",
   "confidence": 0.0-1.0}

Return [] when the message expresses no preference. MOST MESSAGES RETURN [].
"add 2 biryani" is an order, not a preference. "how much is the naan" is a
question. Only extract when the diner is saying something about what they LIKE,
DISLIKE, or CANNOT eat.

USE ONLY THESE KEYS. A key you invent is discarded, so a near-miss is worse
than returning nothing:
{vocabulary}

Rules:
- "I'm vegetarian" -> [{{"node":"veg","polarity":"likes","confidence":0.95}}]
- "no mushroom please" -> [{{"node":"mushroom","polarity":"avoids","confidence":0.9}}]
- "something not too spicy" -> [{{"node":"mild","polarity":"likes","confidence":0.85}}]
- A preference about ONE order ("no onion in this one") is still a preference.
- Do NOT infer. "I ordered biryani" is not "likes biryani" — that is recorded
  elsewhere from the order itself.
- Do NOT extract allergies or medical conditions. If someone says they are
  allergic to something, record it as "avoids" of the ingredient if the
  ingredient is in the list, and nothing otherwise."""


_JSON_ARRAY = re.compile(r"\[.*\]", re.DOTALL)


class PreferenceExtractor:
    """Proposes taste nodes from free text. Proposals only — never writes."""

    def __init__(self, dispatcher: Dispatcher | None = None) -> None:
        self._dispatcher = dispatcher or Dispatcher()

    async def extract(self, text: str, language: str = "en") -> list[dict]:
        """Nodes this message implies. Returns [] on any failure at all.

        Never raises. A model outage, a timeout, unparseable output — all of
        them mean "no preference learned from this message", which is a state
        the whole feature already handles, because it is the state every diner
        starts in.
        """
        if not (text or "").strip():
            return []

        # The normal tier. This is a small structured-extraction task, not
        # reasoning: routing it to the complex model would triple the cost of a
        # background job to no measurable benefit.
        decision = RoutingDecision(
            intent=Intent.customer_preference_based_request,
            model=self._model_for_normal(),
            confidence=1.0,
            complexity=Complexity.normal,
            language=language,
        )
        messages = [
            {
                "role": "system",
                "content": SYSTEM_PROMPT.replace("{vocabulary}", _vocabulary_prompt()),
            },
            {"role": "user", "content": text[:1000]},
        ]

        try:
            raw, _attempts = await self._dispatcher.complete(
                decision, messages, max_tokens=200, temperature=0.0
            )
        except DispatchError as exc:
            log.warning("extractor could not reach a model: %s", exc)
            return []
        except Exception:  # noqa: BLE001
            log.exception("extractor failed")
            return []

        return self._parse(raw)

    def _model_for_normal(self):
        """Whatever `routing.json` already maps this intent to.

        Reusing the existing mapping rather than naming a model here means the
        extractor moves with the rest of the router when a tier is repointed,
        and no model name is hardcoded outside config — the property §5 of the
        README calls the seam.
        """
        from app.router.config import get_config

        return get_config().model_for_intent(Intent.customer_preference_based_request)

    def _parse(self, raw: str) -> list[dict]:
        """Strict-ish JSON parsing, then the vocabulary filter.

        Models wrap JSON in fences and prose despite being told not to, so the
        array is extracted by regex before parsing. That is tolerance of
        FORMAT, not of content — every key still has to survive `resolve()`.
        """
        if not raw:
            return []
        match = _JSON_ARRAY.search(raw)
        if not match:
            return []
        try:
            parsed = json.loads(match.group(0))
        except (ValueError, TypeError):
            log.debug("extractor returned unparseable JSON: %r", raw[:200])
            return []
        if not isinstance(parsed, list):
            return []

        out: list[dict] = []
        for element in parsed[:MAX_NODES]:
            if not isinstance(element, dict):
                continue
            key = resolve(str(element.get("node", "")))
            if key is None:
                log.debug("dropping out-of-vocabulary node %r", element.get("node"))
                continue
            # Allergen keys are never accepted from a model. The extractor is
            # not allowed to form a medical belief — see the module docstring.
            if key in ALLERGEN_KEYS:
                log.info("refusing model-inferred allergen %r", key)
                continue
            try:
                confidence = float(element.get("confidence", 0.0))
            except (TypeError, ValueError):
                continue
            if confidence < MIN_CONFIDENCE:
                continue
            polarity = "avoids" if element.get("polarity") == "avoids" else "likes"
            out.append(
                {"node": key, "polarity": polarity, "confidence": min(confidence, 1.0)}
            )
        return out
