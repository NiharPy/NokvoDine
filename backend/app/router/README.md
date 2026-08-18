# Intent router

Decides **which model answers a message**. It never answers one.

```python
from app.router import route

decision = await route("rendu chicken biryani add cheyyi")
decision.as_contract()
# {"intent": "simple_cart_add", "model": "phi-4-mini",
#  "confidence": 0.99, "complexity": "simple"}
```

The caller takes `decision.model`, looks up its Azure deployment, and makes the
answering call itself. Nothing in this package talks to the answering model.

---

## How a message gets a label

Three tiers, cheapest first. Each may decline; a tier that errors is logged and
skipped.

| Tier | Mechanism | Cost | Share of traffic |
|---|---|---|---|
| `fastpath` | exact match against a labelled exemplar | free, ~0ms | ~32% |
| `embedding` | kNN over 389 multilingual exemplars | one embedding call, ~50ms | ~64% |
| `llm` | phi-4-mini structured labelling | one chat call, ~500ms | ~4% |

The LLM tier runs only when the embedding tier is unsure **or** the message
looks like it carries several asks — kNN returns one intent by construction, so
it structurally cannot see a second one.

### "Isn't the fast path keyword matching?"

No. It matches the *whole normalized message* against strings a human already
labelled. It cannot generalise, and it cannot invent a label. Nothing anywhere
maps a keyword to an intent — `"add two biryanis and tell me my last order"`
does not match the exemplar `"add two chicken biryanis"` and falls straight
through to the semantic tiers.

### "The router calls an LLM — doesn't that break the rule?"

The rule is that the router must not call the **answering** model. It doesn't.
The tier-2 call *labels* the message and returns JSON; the diner never sees its
output. Dispatching the answer is the caller's job, after the decision returns.

---

## Routing policy

Rules apply in this order. Each contributes **at most one tier** of escalation,
and they are combined by taking the highest result rather than by summing —
stacking would send a mildly-uncertain bilingual multi-intent message to the
top tier on three separate technicalities.

1. **confidence < 0.60** → floor model (`deepseek-flash`), stop.
2. **multi-intent breadth** → maybe one tier up.
3. **confidence in [0.60, 0.85]** → one tier up.
4. **declared language gap** → one tier up.

Multi-intent is *scored*, not maxed:

```
score = rank(hardest intent) + 0.34 × extra intents + 0.17 × constraints
```

Escalate only when the score rises `escalate_at` above its own base. This is
what stops *"best biryani under ₹500, add two, and what did I order last
time"* — three intents plus a budget — from defaulting to the most expensive
model when Mistral handles it fine.

**Language never moves the model.** It is detected, recorded on the decision,
and ignored — unless `language_capability` explicitly declares a model weak in
that language. That list ships **empty**: per-model Telugu and Hindi quality has
not been measured, and guessing would silently inflate cost.

---

## Configuration

Everything routable lives in [`routing.json`](routing.json). Repointing an
intent is an edit plus a restart, never a code change:

```json
"intent_routing": { "item_price": "mistral-small" }
```

`ROUTER_CONFIG_PATH` overrides the file per environment. The config is
**validated at load** — an unknown intent, a missing intent, a model that isn't
declared, or inverted thresholds all fail startup loudly. A silent fallback
would route traffic to the wrong model for weeks before anyone noticed.

Reload without a restart: `POST /api/router/config/reload?confirm=true`.

---

## Testing

Two suites, deliberately separate.

**Offline** — `pytest`, 186 tests, ~0.1s, no network, no credentials. Covers
the policy, config validation, taxonomy, normalization, tier orchestration and
degradation. This gates every commit and must never be flaky.

**Live** — `tests/eval/run_eval.py`, hits real Azure endpoints, costs money.
Answers the question the offline suite cannot: *is the classifier accurate?*

```bash
export AZURE_AI_ENDPOINT=https://nokvoprod.cognitiveservices.azure.com/
export AZURE_AI_API_KEY=...
.venv/bin/python tests/eval/run_eval.py            # --verbose for every case
```

Latest run over 72 labelled cases:

| Metric | Result |
|---|---|
| **Model accuracy, unseen phrasings** | **92%** (45/49) |
| Model accuracy, overall | 94% |
| Intent accuracy | 99% |
| Telugu / Tenglish / Hinglish | 100% / 100% / 94% |
| Latency p50 / p95 | 490ms / 2.9s |

The **unseen** row is the number to trust. Some golden cases are verbatim
exemplars, and scoring those measures recall of a string the router was handed,
not generalisation — the harness separates them for exactly that reason.

Watch the tier mix. If the `llm` share climbs much above ~5%, the exemplar set
has gaps and cost is drifting up.

---

## Adding an intent

1. Add it to `Intent` and `INTENT_COMPLEXITY` in `taxonomy.py`.
2. Add exemplars in `exemplars.py` — **including non-English phrasings**, or a
   Hindi/Telugu message can never match it. A test enforces this.
3. Map it in `routing.json`. A test enforces that too.
4. Add golden cases to `tests/eval/golden_set.jsonl`.

The index rebuilds automatically: it is keyed by a hash of the exemplar set, so
a stale index cannot outlive the labels it came from.

---

## Known limits

- **Tier 2 is only best-effort deterministic.** Temperature is 0 and the schema
  is closed, but it is still a model. Tiers 0 and 1 are fully deterministic,
  and they handle ~96% of traffic.
- **The classifier shares phi-4-mini's 20K TPM** with whatever the router then
  routes *to* phi-4-mini. Fine at current volume; watch for 429s.
- **`language_capability` is unpopulated** — see above.
- **On total classifier failure the router returns `deepseek-flash`**, the
  expensive model. Safe for answer quality, bad for an outage bill. Change
  `failure.on_classifier_failure` if that trade is wrong for you.
