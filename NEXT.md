# Next up — router hardening and activation

Three workstreams left from the router build (README §17). Written 2026-08-17.

Recommended order: **A → C → B.** A is cheap and blocks deployment; C is what
makes the router actually do something; B is tuning that is easier to judge
once C exists.

> **A is DONE** (2026-08-17). See README §18. Two things this plan got wrong:
> `azure.extensions` is a **dynamic** parameter, so no restart was needed and no
> downtime was taken; and `pg_diskann` is allow-listed but is *not* created by
> `CREATE EXTENSION vector` — only `vector` came up.
>
> **B and C are also DONE** (2026-08-17). See README §19. All three workstreams
> complete. The open item is now phi-4-mini failing on-topic in *English*, which
> needs grounding in the prompt, not routing.

---

## A. Move the exemplar index into pgvector

**Why now:** the index caches to `/tmp/nokvo-router-index/*.npz`. Container Apps
replaces its filesystem on every deploy, so every cold start would re-embed 389
exemplars — ~389 embedding calls and several seconds before the router answers
its first message. It also duplicates the index in every replica's memory.

`vector` and `pg_diskann` are both allow-listed on `nokvo-dine-pg-test`
(Postgres 16) and neither is enabled yet.

### Steps

1. **Enable the extension.**
   ```bash
   az postgres flexible-server parameter set -g rg-nokvo-dine-test \
     -s nokvo-dine-pg-test -n azure.extensions -v vector,pg_diskann
   ```
   ⚠️ **This requires a server restart.** Schedule it — the console and the
   router both lose their database for a minute or two. Then
   `CREATE EXTENSION vector;` in `nokvodine`.

2. **Schema** — one Alembic revision, new table `exemplar_vectors`:

   | Column | Type | Note |
   |---|---|---|
   | `id` | int PK | |
   | `fingerprint` | `varchar(32)`, indexed | sha256 of the exemplar set + deployment |
   | `intent` | `varchar(64)`, indexed | |
   | `text` | `text` | the exemplar itself, for debugging |
   | `embedding` | `vector(1536)` | text-embedding-3-small dimensionality |

   Index: start with HNSW (`vector_cosine_ops`). `pg_diskann` is available and
   better at scale, but 389 rows does not need it — revisit past ~100k.

   **Keep the fingerprint.** It is what makes a stale index impossible: editing
   `exemplars.py` changes the hash, and rows under the old hash are ignored and
   then deleted. That logic already exists in `embedding.py`; it carries over
   unchanged.

3. **Do the kNN in Postgres, not in Python.** Replace the numpy dot product
   with a `<=>` cosine query returning top-k. Rationale: no per-replica memory,
   no cold start, and it scales past the point where loading everything into
   each process stops being sensible. The extra round trip is ~5ms against an
   embedding API call of ~50ms — noise.

   The confidence maths must not change: still per-intent **max** similarity
   over the top-k, still the routing-aware margin penalty (only when the
   runner-up routes to a different model). Express the per-intent max in SQL
   with `DISTINCT ON (intent)`.

4. **Build path.** A `python -m app.router.build_index` command that embeds any
   exemplars missing for the current fingerprint and upserts them. Idempotent,
   safe to run on deploy.

5. **Delete the `.npz` cache path** and `ROUTER_INDEX_DIR` once the above works.
   Leaving both means two sources of truth and one of them will go stale.

### Verification
- `alembic upgrade head`; `python -m app.router.build_index` twice — second run
  makes **zero** embedding calls.
- Restart the process; confirm zero embedding calls at startup.
- `tests/eval/run_eval.py` — unseen accuracy still ~92%. **This number must not
  move.** If it does, the SQL kNN is not reproducing the numpy maths.
- Offline suite stays green (it stubs the embedder, so it should be unaffected —
  if it breaks, the abstraction leaked).

---

## B. Measure `language_capability` instead of guessing

**Why:** `routing.json` ships it empty, so the escalation hook exists but has
never fired. The open question is real: phi-4-mini serves every simple intent,
and nobody has checked whether it answers a Telugu question adequately — or in
Telugu at all.

### Design

New harness `tests/eval/language_eval.py`, separate from `run_eval.py` because
it measures **answer** quality, not routing.

For each of the 3 models × 6 languages (en, hi, te, hi-en, te-en, plus a mixed
control), send ~8 prompts drawn from the tier that model actually serves —
there is no point testing phi-4-mini on complex planning, since it never
receives it.

Two measurements, deliberately different in kind:

1. **Script fidelity (objective, cheap).** Does a question in Telugu script get
   an answer in Telugu script? Reuse `_script_counts()` from `normalize.py`.
   This alone catches the most likely real failure — a model silently replying
   in English to a Telugu diner.
2. **Adequacy (subjective, LLM-judged).** deepseek-flash as judge against a
   fixed rubric: is the answer on-topic, factually consistent with the prompt,
   and fluent. Report the raw responses too — **an LLM judge is evidence, not
   proof**, and a human should skim the failures before anything is written
   into config.

### Populating the config

Add a language to `language_capability[model]` **only** where the measurement
shows a clear failure — script infidelity above ~20%, or adequacy below ~80%.
An empty list stays the honest answer if nothing fails. Record the measured
numbers and the date in `routing.json`'s `_comment`, so the next person knows
what the entry is based on and when it should be re-checked.

**Cost:** ~150 model calls plus judging. Trivial, but it does consume the
shared 20K TPM — run it off-peak.

### Verification
- Harness prints a model × language matrix with both metrics.
- Any config change is accompanied by the run that justifies it.
- `test_language_alone_never_changes_the_model` still passes for languages with
  no declared gap — the guarantee only bends where measurement says it must.

---

## C. Wire the router into a caller

**Why:** the router returns decisions that nothing consumes. `/api/router/route`
works and is tested, but no code path takes a decision and dispatches to the
chosen deployment. Until something does, this is measured and unused.

### The boundary to preserve

The router must not call the answering model. So the dispatcher is a **separate
module** — `app/chat/` — that depends on the router, never the reverse:

```
message → router.route() → decision → dispatcher → Azure deployment → reply
```

`decision.model` → `config.deployment_for(model)` → the Azure call. The mapping
from model name to deployment already exists in `routing.json` and is tested
against the live deployment names.

### Scope

Build `POST /api/chat` in the FastAPI backend: route, dispatch, stream back.

**Do not touch `webhook.py` or `agent.py`.** They are the stdlib App Review
artifact (README §4) and must keep running unchanged until approval lands.
Wiring the WhatsApp path to this is the P0 migration in README §6, and it is a
separate piece of work.

Emit the **AI SDK data-stream protocol** on the way out, because the frontend
decision in README §3 depends on it — doing it now means the merchant copilot
(README §7) has a backend to talk to rather than needing a second one later.

### Things that will bite

- **Streaming plus routing.** The routing decision must be made before the
  first token, so the ~50ms embedding call sits in the critical path. Budget
  for it, and consider returning the decision as the first stream event so the
  client can show which model is answering.
- **429s.** The classifier and the answering call share phi-4-mini's 20K TPM.
  This is the change that makes contention real. Handle 429 by falling back one
  tier *up* (mistral-small has its own quota), and log it — a rising fallback
  rate is the signal to request more quota.
- **Money still never touches a model.** README §5. The dispatcher may talk
  about prices; it must not compute them.

### Verification
- `curl POST /api/chat` in each of the six languages; confirm the decision
  matches what `/api/router/route` returns for the same message.
- Force a 429 (or stub one) and confirm the tier-up fallback fires.
- `python3 simulate.py` — still ₹480. The stdlib demo must not notice any of
  this.

---

## Not in scope

Menu → Postgres for the WhatsApp agent (README §6 P0), Embedded Signup (blocked
on App Review), the merchant copilot UI, and allergens.
