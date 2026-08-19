"""LLM tier — the intent authority.

Promoted from backstop to primary on 2026-08-17 after the 1500-case benchmark:
the embedding tier was answering 85.2% of traffic at 45% unseen accuracy, doing
retrieval rather than understanding. Similarity is not intent, so the model that
can actually read the sentence decides what it means.

Runs on **gpt-5.4-nano**, not phi-4-mini. Measured reasons:
  * phi-4-mini scored 0/5 clean on persona and instruction-following, and mixed
    Devanagari/Telugu/Tamil script in a single Telugu reply
  * it emitted malformed JSON repeatedly under load
    (`{"intents": 0.1, "intents": 1, ...}`)
  * nano holds 5000 units of quota against phi-4-mini's 20, so it can carry
    every message where phi-4-mini could not

To be explicit about the rule that looks broken here but isn't: the spec says
the router must not call the final LLM. It doesn't. This call *labels* the
message and never answers the diner — answering is `app/chat`'s job, after the
routing decision returns.

Two behaviours the benchmark forced:

`unknown` is a first-class outcome. It used to be capped at 0.3 confidence and
overridden by any embedding neighbour, which made it unreachable — 0 of 1500
predictions. A genuine rejection now stands.

Multi-intent returns **primary + secondary**. Forcing one atomic label onto
"show me something under 400 and add two if I like it" scored 16.7%; the
message really does contain two operations.

v5 (2026-08-17) — every intent now carries a definition. Before this the prompt
listed 36 bare intent *names* and defined only the four cart intents, so the
model had to guess what the other 32 labels meant. The v4 error analysis showed
exactly what guessing cost:

  * `general_restaurant_question` had become an uncertainty sink — 100 false
    positives at 25.9% precision, absorbing short, vague and non-English
    messages of every kind. It has one real meaning (services and policies) and
    now says so, plus an explicit "this is not the fallback".
  * `allergen_question` / `dietary_question` / `ingredient_question` were
    collapsing into each other (35 errors). They differ by what is being
    ASKED, not by the substance named: contains-this-allergen vs
    fits-my-regime vs what-is-in-it.
  * `reorder_request` was landing on `unknown` (9) because the v4 unknown rule
    — "points at something earlier and names nothing concrete" — literally
    describes "same as last time". An order history is a resolvable referent.
  * `simple_confirmation` was the single worst intent at 44.9% recall: "haan",
    "yes please", "thats fine" went to `general_restaurant_question`.

The definitions are keyed off `Intent` and asserted complete at import, so
adding an intent to the taxonomy without defining it here fails loudly rather
than silently shipping another undefined label.
"""

from __future__ import annotations

import json
import logging
import os
import re

import httpx

from app.router.config import get_config
from app.router.schemas import Classification
from app.router.taxonomy import INTENT_COMPLEXITY, Intent, complexity_rank

log = logging.getLogger("nokvo.router.llm")

_INTENT_VALUES = [i.value for i in Intent if i is not Intent.unknown]

# Every intent, defined. Grouped by TOPIC rather than by complexity tier on
# purpose: grouping by tier taught the model to pick a difficulty first and an
# intent second, which is how "complex_" labels ended up on two-constraint
# requests. Definitions say what the customer WANTS, since that is the axis the
# taxonomy actually splits on.
_GROUPS: tuple[tuple[str, tuple[tuple[Intent, str], ...]], ...] = (
    (
        "CART AND ORDERS",
        (
            (Intent.simple_cart_add, "put a new item, or more of an item, into the cart being built"),
            (Intent.simple_cart_remove, "take an item out of the cart entirely"),
            (Intent.simple_cart_update, "change the quantity or option of something already in the cart"),
            (Intent.multi_item_order, "an order listing TWO OR MORE DIFFERENT dishes at once"),
            (Intent.order_modification, "change an ALREADY-PLACED order, or how the food is prepared or delivered"),
            (Intent.simple_cancellation_request, "cancel the order, or tell you not to send it"),
            (Intent.simple_confirmation, "bare agreement or acknowledgement of something you offered"),
            (Intent.order_status, "where an already-placed order is, how long it will take, who is delivering it"),
        ),
    ),
    (
        "MENU FACTS",
        (
            (Intent.menu_lookup, "open-ended: what do you have, what is on today"),
            (Intent.item_availability, "is a NAMED item in stock right now"),
            (Intent.item_price, "what something costs, including delivery and packing charges"),
            (Intent.ingredient_question, "what a dish is made of, in general"),
            (Intent.allergen_question, "whether a dish CONTAINS a named common allergen — nuts, peanut, dairy, milk, egg, gluten, wheat, soy, shellfish"),
            (Intent.dietary_question, "whether a dish fits a dietary REGIME, or exists in a without-X version — veg, non-veg, vegan, jain, halal, eggless, no onion or garlic"),
            (Intent.menu_comparison, "comparing TWO OR MORE dishes on this menu against each other"),
        ),
    ),
    (
        "RESTAURANT FACTS",
        (
            (Intent.greeting, "hello, and 'is anyone there'"),
            (Intent.restaurant_hours, "opening and closing times, whether you are open now, which days you are closed"),
            (Intent.restaurant_location, "address, where you are, directions, and whether you deliver to a named area"),
            (Intent.general_restaurant_question, "SERVICES AND POLICIES ONLY: parking, seating, AC, table booking, party or bulk or catering orders, payment methods and COD, taxes and GST, offers and coupons, combos, minimum order"),
            (Intent.restaurant_comparison, "comparing outlets or restaurants against each other"),
        ),
    ),
    (
        "RECOMMENDATIONS",
        (
            (Intent.general_food_recommendation, "'what should I eat' with NOTHING named — no dish, no dish type, no cuisine"),
            (Intent.dish_recommendation, "recommend a specific dish, including the best or most popular one, or the best within a named DISH TYPE — pizza, curry, starter"),
            (Intent.cuisine_recommendation, "a CUISINE or meal occasion is named — Andhra, South Indian breakfast, Chinese"),
            (Intent.personalized_recommendation, "'pick for me', 'something I would like' — their taste, without analysing history"),
            (Intent.multi_constraint_recommendation, "a recommendation with ONE OR TWO constraint families, for one group treated uniformly"),
            (Intent.complex_multi_constraint_search, "THREE OR MORE constraint families, or sub-groups with different needs"),
            (Intent.complex_personalized_recommendation, "suggest something NEW by reasoning over their order history"),
            (Intent.multi_restaurant_discovery, "searching across several restaurants, not one menu"),
        ),
    ),
    (
        "MEMORY AND HISTORY",
        (
            (Intent.reorder_request, "send the SAME thing as before — 'same as last time', 'the usual'"),
            (Intent.previous_order_reference, "ASK about past orders, without reordering them"),
            (Intent.complex_previous_order_analysis, "analytics over history: patterns, averages, spend, trends over time"),
            (Intent.customer_preference_based_request, "the customer STATES a standing preference for you to remember"),
        ),
    ),
    (
        "HARD ASKS",
        (
            (Intent.complex_reasoning_request, "work out value or arithmetic: is X cheaper than Y, cheapest way to feed N, best-value combo"),
            (Intent.complex_planning_request, "build a plan or schedule: a week of dinners, a birthday dinner for twelve"),
            (Intent.ambiguous_multi_intent_request, "THREE OR MORE distinct asks in one message"),
            (Intent.unknown, "the message refers to something and names nothing identifiable"),
        ),
    ),
)

_DEFINED = {intent for _, members in _GROUPS for intent, _ in members}
assert _DEFINED == set(Intent), (
    "every Intent needs a definition in _GROUPS — the model cannot classify a "
    f"label it has never been told the meaning of: missing {set(Intent) - _DEFINED}"
)

_CATALOGUE = "\n\n".join(
    title + "\n" + "\n".join(f"  {i.value}\n    {d}" for i, d in members)
    for title, members in _GROUPS
)

SYSTEM_PROMPT = """You label customer messages for an Indian restaurant's
WhatsApp ordering assistant. You label only — never answer the message.

Return ONLY a JSON object, no prose, no markdown fence:
{"primary_intent": "<intent>",
 "secondary_intents": ["<intent>", ...],
 "constraints": <int>,
 "language": "<en|hi|te|hi-en|te-en|mixed>",
 "confidence": <0..1>}

Rules:
- "primary_intent": the DOMINANT thing the customer wants. Exactly one, and it
  must be one of the labels defined below. Never invent a label.
- "secondary_intents": other distinct operations in the same message. Usually
  empty. Use it when the message genuinely asks for more than one thing.
- "constraints": count distinct constraint FAMILIES stated — budget, party
  size, dietary, spice, timing. Families, not words. 0 if none.
- "confidence": your genuine certainty in primary_intent. Be honest: use 0.5
  when torn, not 0.9. Calibration matters more than looking sure.

=== THE LABELS ===

%s

=== DECIDING BETWEEN LABELS THAT LOOK ALIKE ===

general_restaurant_question IS NOT A FALLBACK.
  Use it only for the services and policies listed above — parking, booking,
  catering, payment, offers, combos, minimum order. If you are unsure what a
  message means, this is the WRONG answer. A short, vague, misspelled or
  non-English message is not automatically a "general" question: read it again
  and pick the label that matches what is being asked. "whats available today"
  is menu_lookup. "how long will it take" is order_status. "haan" is
  simple_confirmation. "anna vintunnara" is greeting. "delivery charge kitna hai"
  is item_price. "do you deliver to kondapur" is restaurant_location.

WHOSE TIMING IS BEING ASKED ABOUT.
  The RESTAURANT's clock -> restaurant_hours: "timings", "timing kya hai",
  "khula hai kitne baje tak", "chutti kab hoti hai", "selavu eppudu".
  THEIR ORDER's clock -> order_status: "how long will it take", "order kab
  aayega", "its been 40 mins", "ara gante ayyindi".

WHAT IS IN THE DISH — three labels, told apart by the QUESTION, not the food.
  "Does it contain <common allergen>?"        -> allergen_question
      "any dairy in this", "anda hai isme", "does this have nuts"
  "Is it <regime>?" or "without X available?" -> dietary_question
      "eggless?", "is this jain", "halal na", "pyaaz lehsun ke bina milega"
  "What is in it?" (open composition)         -> ingredient_question
      "whats in the biryani", "ingredients pls", "what goes into the curry",
      "ingredients batao bhai", "deentlo emi unnayi", "curry lo emi vestaru"
  ingredient_question is the DEFAULT of these three, and it is the answer
  whenever the question is about the food itself rather than about an allergen
  or a regime. It covers any ORDINARY ingredient, named or not: "does this have
  onion", "is there garlic in this", "does the pizza have mushroom", "deentlo
  pyaaz unda", "vellulli vesara".
  What decides allergen_question is naming an allergen CLASS — nuts, dairy,
  milk, egg, gluten, wheat, soy, shellfish — or mentioning an allergy, whether
  the question is about presence or absence: "anda hai isme", "any dairy in
  this", "gluten free hai", "is it nut free".
  Naming a SPECIFIC foodstuff that merely happens to belong to such a class is
  an ordinary ingredient question: "isme kaju hai kya", "does the pizza have
  mushroom", "deentlo jeedipappu unda". Cashew is a foodstuff; "nuts" is a class.
  dietary_question is for named REGIMES rather than substances — vegetarian,
  non-veg, vegan, jain, halal, sattvic, eggless — and for without-X requests
  where X is not a listed allergen: "pyaaz lehsun ke bina milega".
  Onion and garlic are ordinary ingredients when their presence is questioned
  and a regime only when their exclusion is: "does this have onion" is
  ingredient_question, "without onion garlic" is dietary_question.

COMPARING beats the attribute compared, but comparing needs TWO SUBJECTS.
  Two or more DISHES weighed against each other is menu_comparison, whatever
  the attribute is — spice, size, price, ingredients. "which is spicier of the
  two" is menu_comparison, not ingredient_question.
  One dish and one attribute is NOT a comparison, however comparative the
  wording sounds: "masala kitna tez hai", "how spicy is it", "masala entha
  ghatuga untundi" ask about a single dish -> ingredient_question.
  Weighing the PLACE rather than a dish — its rating, its overall quality, or
  whether it is cheap — is restaurant_comparison, including bare comparatives
  with no dish named: "which is cheaper", "whose rating is better", "edi
  chowka", "veetilo edi manchidi".

STATING a preference is not ASKING a question.
  "always make it mild for me", "i dont eat spicy food keep that in mind",
  "i prefer less oil in everything", "yaad rakho main shakahari hun" — the customer is
  recording a standing preference: customer_preference_based_request. A
  question about one dish ("is this vegetarian") is dietary_question.

THEIR OWN ORDER HISTORY IS NOT UNKNOWN.
  "same as last time", "the usual", "jo roz leta hu wahi", "ade malli
  pampandi", "pichli baar wala hi bhej do" -> reorder_request. The referent is
  their order history, which is identifiable, so this is never unknown.
  Asking what they ordered, with no order placed -> previous_order_reference.
  Asking about spend, averages or patterns -> complex_previous_order_analysis.
  "tell me my last order and send it again" -> reorder_request: the ask ends
  in an order.

CONFIRMATION vs UNKNOWN.
  Agreement with something you offered -> simple_confirmation: "yes please",
  "ok", "sure", "thats fine", "haan", "sare", "sari", "theek hai".
  Filler that defers, reverses, or asks your opinion instead of answering ->
  unknown: "hold on", "actually no", "what do you think", "that one".

LABEL THE OPERATION, NOT THE MISSING DETAIL.

  You are reading ONE message with no view of the conversation, the cart, or the
  order. Most real messages lean on something you cannot see — "it", "this",
  "that one", or an object left out entirely. That is normal, and it never
  changes the label: classify the OPERATION being requested and let the
  assistant resolve the reference afterwards.

      "make it one"        a quantity is changing   -> simple_cart_update
      "full plate kar do"  an option is changing    -> simple_cart_update
      "wo wala daal do"    something is being added -> simple_cart_add
      "isme kya kya hai"   asks a composition       -> ingredient_question
      "unda?"              asks availability        -> item_availability
      "rate cheppu"        asks a price             -> item_price
      "timings"            asks opening hours       -> restaurant_hours
      "pampakandi"         stops the order          -> simple_cancellation_request

  Not knowing WHICH dish, WHICH line of the cart, or WHICH order is meant is
  missing DETAIL, never a missing intent. Two words are enough to carry an
  operation, and repetition is emphasis rather than confusion — "hai kya hai
  kya" is still item_availability.

  Only when the OPERATION itself cannot be identified is there no intent:
  "you know what i mean", "what do you think", "hold on", "just do it".
  There the customer has not said what they want done at all — no quantity, no
  question, no dish, no order, nothing to act on.

  Handing you the food choice IS an operation — choose for me:
  "you decide", "aap hi decide kar do", "aap hi tay kar do", "pick for me",
  "meere decide cheyyandi" -> personalized_recommendation.

HOW BIG IS THE ASK.
  One or two constraint families, one group treated the same way ->
  multi_constraint_recommendation. "something under 400 for 3 people",
  "cheap and filling under 200".
  Three or more families, OR sub-groups needing different things ->
  complex_multi_constraint_search. "8 people half veg half non veg under 4000
  by 1pm", "fifteen people two jain one diabetic under 8000 by seven".
  A party or a large group does NOT by itself make it planning. Ten people with
  mixed dietary needs and a budget is still a search for matching items.
  complex_planning_request needs an actual plan or schedule to be BUILT — a
  week of dinners, a multi-course event, "plan", "arrange", "build me a".
  Asked to WORK OUT which option is better value -> complex_reasoning_request.

WHAT THE CUSTOMER WANTS BACK decides recommendation vs analysis.
  Wants a SUGGESTION to act on -> complex_personalized_recommendation, even
  when they tell you to read their history first: "look at my orders and tell
  me what im missing out on", "im bored of what ive ordered, suggest something".
  Wants a FACT about their own behaviour -> complex_previous_order_analysis:
  spend, averages, patterns, trends, "am i ordering more non veg lately".

IS A SERVICE OR A DISH BEING ASKED ABOUT.
  Availability or cost of a SERVICE is a policy question, however the words
  read: "cod unda", "do you take cards", "gst alag se lagta hai kya", "is GST
  extra" -> general_restaurant_question.
  Availability or cost of FOOD -> item_availability or item_price.

HOW MANY ASKS — COUNT THEM BEFORE YOU CHOOSE.
  First count the distinct things the customer wants answered or done. Do this
  explicitly; the count decides the label, and it is easy to under-count a long
  run-on message where each ask is only two or three words.

    3 or more  -> ambiguous_multi_intent_request, always, regardless of how
                  naturally one of them seems to dominate
    exactly 2  -> dominant ask as primary, the other in secondary_intents
    1          -> that one intent

  The boundary between 2 and 3 is genuinely one ask wide, and the messages look
  almost identical. Count, do not skim:

    "khula hai aur mutton biryani hai kya"
        open? + mutton biryani?                       = 2 -> item_availability
    "khula hai kya mutton biryani hai aur price kya hai"
        open? + mutton biryani? + price?              = 3 -> ambiguous
    "open unda mutton biryani unda rate entha"
        open? + mutton biryani? + rate?               = 3 -> ambiguous
    "what do you recommend also is there parking and do you take cards"
        recommend + parking + cards                   = 3 -> ambiguous
    "kuch acha batao cart me daalo aur pichla order bhi batao"
        recommend + add to cart + past order          = 3 -> ambiguous

  Within a 2-ask message, an explicit add wins over a question beside it:
  "whats the price of shawarma and add one" is simple_cart_add with item_price
  secondary.
  A list of two or more DIFFERENT dishes is ONE ask, not many: "two biryanis a
  naan and a gulab jamun" is multi_item_order.
  An add with no item named is still simple_cart_add: "add cheyyi", "add kar do
  na yaar". Missing information needed to ANSWER is not a missing intent, and
  never makes a message ambiguous_multi_intent_request or unknown.

CART BOUNDARIES — the deciding questions, in order:
    1. Has the order already been placed, or is this about preparation or
       delivery? -> order_modification
    2. Is an item leaving the cart? -> simple_cart_remove
    3. Is a quantity or option of an existing cart line changing?
       -> simple_cart_update
    4. Otherwise, something is being added -> simple_cart_add

The message may be English, Hindi, Telugu, or a romanised mix, with typos,
slang ("bhai", "anna", "yaar", "akka"), missing punctuation, or speech-to-text
artefacts. Language NEVER changes the intent: "add two biryanis", "do biryani
add karo" and "rendu biryani add cheyyi" are all simple_cart_add.""" % _CATALOGUE

# Few-shots cover the boundaries the v4 analysis showed the model getting wrong,
# with the language spread those errors had. Drawn from the dev split only —
# using a holdout message here would leak the test set into the prompt.
FEWSHOT: list[tuple[str, str]] = [
    (
        "biryani ka price kya hai?",
        '{"primary_intent": "item_price", "secondary_intents": [], '
        '"constraints": 0, "language": "hi-en", "confidence": 0.96}',
    ),
    (
        "rendu chicken biryani add cheyyi",
        '{"primary_intent": "simple_cart_add", "secondary_intents": [], '
        '"constraints": 0, "language": "te-en", "confidence": 0.95}',
    ),
    (
        "anna spicy takkuva undedhi suggest cheyyi",
        '{"primary_intent": "general_food_recommendation", "secondary_intents": [], '
        '"constraints": 1, "language": "te-en", "confidence": 0.9}',
    ),
    (
        "show me chicken biryani under 400 and add two to my cart",
        '{"primary_intent": "multi_constraint_recommendation", '
        '"secondary_intents": ["simple_cart_add"], "constraints": 1, '
        '"language": "en", "confidence": 0.88}',
    ),
    (
        "do that thing you know what i mean",
        '{"primary_intent": "unknown", "secondary_intents": [], "constraints": 0, '
        '"language": "en", "confidence": 0.85}',
    ),
    (
        "unda?",
        '{"primary_intent": "item_availability", "secondary_intents": [], '
        '"constraints": 0, "language": "te-en", "confidence": 0.7}',
    ),
    # --- cart boundary, adversarial: near-identical surface, different intent
    (
        "make that 3 biryanis",
        '{"primary_intent": "simple_cart_update", "secondary_intents": [], '
        '"constraints": 0, "language": "en", "confidence": 0.93}',
    ),
    (
        "adi two nundi one cheyyi",
        '{"primary_intent": "simple_cart_update", "secondary_intents": [], '
        '"constraints": 0, "language": "te-en", "confidence": 0.9}',
    ),
    (
        "already order chesa inko biryani add cheyyi",
        '{"primary_intent": "order_modification", "secondary_intents": [], '
        '"constraints": 0, "language": "te-en", "confidence": 0.9}',
    ),
    (
        "cart lo okati teesey",
        '{"primary_intent": "simple_cart_remove", "secondary_intents": [], '
        '"constraints": 0, "language": "te-en", "confidence": 0.92}',
    ),
    (
        "biryani takkuva karam ga cheyyandi",
        '{"primary_intent": "order_modification", "secondary_intents": [], '
        '"constraints": 1, "language": "te-en", "confidence": 0.9}',
    ),
    # --- unknown precision: informal + misspelled is NOT unknown
    (
        "hw mch",
        '{"primary_intent": "item_price", "secondary_intents": [], '
        '"constraints": 0, "language": "en", "confidence": 0.75}',
    ),
    (
        "bhai bhai suno",
        '{"primary_intent": "greeting", "secondary_intents": [], '
        '"constraints": 0, "language": "hi-en", "confidence": 0.8}',
    ),
    # --- the uncertainty sink: short/vague/non-English is NOT "general"
    (
        "haan",
        '{"primary_intent": "simple_confirmation", "secondary_intents": [], '
        '"constraints": 0, "language": "hi", "confidence": 0.88}',
    ),
    (
        "thats fine",
        '{"primary_intent": "simple_confirmation", "secondary_intents": [], '
        '"constraints": 0, "language": "en", "confidence": 0.9}',
    ),
    (
        "actually no",
        '{"primary_intent": "unknown", "secondary_intents": [], '
        '"constraints": 0, "language": "en", "confidence": 0.6}',
    ),
    (
        "evaraina unnara",
        '{"primary_intent": "greeting", "secondary_intents": [], '
        '"constraints": 0, "language": "hi", "confidence": 0.85}',
    ),
    (
        "aaj kya special hai",
        '{"primary_intent": "menu_lookup", "secondary_intents": [], '
        '"constraints": 0, "language": "hi-en", "confidence": 0.9}',
    ),
    (
        "delivery boy number ivvandi",
        '{"primary_intent": "order_status", "secondary_intents": [], '
        '"constraints": 0, "language": "te-en", "confidence": 0.92}',
    ),
    (
        "delivery charge kitna hai",
        '{"primary_intent": "item_price", "secondary_intents": [], '
        '"constraints": 0, "language": "te-en", "confidence": 0.88}',
    ),
    (
        "do you do party orders",
        '{"primary_intent": "general_restaurant_question", "secondary_intents": [], '
        '"constraints": 0, "language": "en", "confidence": 0.94}',
    ),
    # --- what is in the dish: allergen vs dietary vs ingredient
    (
        "anda hai isme",
        '{"primary_intent": "allergen_question", "secondary_intents": [], '
        '"constraints": 0, "language": "hi-en", "confidence": 0.88}',
    ),
    (
        "guddu lekunda unda",
        '{"primary_intent": "dietary_question", "secondary_intents": [], '
        '"constraints": 1, "language": "te-en", "confidence": 0.85}',
    ),
    (
        "whats in the biryani",
        '{"primary_intent": "ingredient_question", "secondary_intents": [], '
        '"constraints": 0, "language": "en", "confidence": 0.94}',
    ),
    (
        "kaunsa zyada teekha hai",
        '{"primary_intent": "menu_comparison", "secondary_intents": [], '
        '"constraints": 0, "language": "hi-en", "confidence": 0.87}',
    ),
    # --- stating a preference vs asking about a dish
    (
        "yaad rakho main shakahari hun",
        '{"primary_intent": "customer_preference_based_request", '
        '"secondary_intents": [], "constraints": 1, "language": "hi", '
        '"confidence": 0.9}',
    ),
    # --- order history is resolvable, never unknown
    (
        "jo roz leta hu wahi",
        '{"primary_intent": "reorder_request", "secondary_intents": [], '
        '"constraints": 0, "language": "hi", "confidence": 0.9}',
    ),
    (
        "pichli baar kya mangaya tha",
        '{"primary_intent": "previous_order_reference", "secondary_intents": [], '
        '"constraints": 0, "language": "hi", "confidence": 0.91}',
    ),
    # --- scale: two constraints is normal, sub-groups make it complex
    (
        "mugguriki 400 lopu emaina",
        '{"primary_intent": "multi_constraint_recommendation", '
        '"secondary_intents": [], "constraints": 2, "language": "te-en", '
        '"confidence": 0.87}',
    ),
    (
        "8 log aadha veg aadha non veg 4000 ke andar 1 baje tak",
        '{"primary_intent": "complex_multi_constraint_search", '
        '"secondary_intents": [], "constraints": 4, "language": "hi-en", '
        '"confidence": 0.88}',
    ),
    (
        "whats the cheapest way to feed 4 people from your menu",
        '{"primary_intent": "complex_reasoning_request", "secondary_intents": [], '
        '"constraints": 2, "language": "en", "confidence": 0.89}',
    ),
    (
        "मेरे पुराने ऑर्डर देखकर कुछ नया बताओ जो मेरे टेस्ट का हो",
        '{"primary_intent": "complex_personalized_recommendation", '
        '"secondary_intents": [], "constraints": 0, "language": "hi", '
        '"confidence": 0.86}',
    ),
    # --- how many asks: three is ambiguous, a dish list is one order
    (
        "kuch acha batao cart me daalo aur pichla order bhi batao",
        '{"primary_intent": "ambiguous_multi_intent_request", '
        '"secondary_intents": ["simple_cancellation_request"], "constraints": 0, '
        '"language": "hi-en", "confidence": 0.87}',
    ),
    (
        "two biryanis a naan and a gulab jamun",
        '{"primary_intent": "multi_item_order", "secondary_intents": [], '
        '"constraints": 0, "language": "en", "confidence": 0.93}',
    ),
    (
        "add kar do na yaar",
        '{"primary_intent": "simple_cart_add", "secondary_intents": [], '
        '"constraints": 0, "language": "hi-en", "confidence": 0.8}',
    ),
    (
        "whats the price of shawarma and add one",
        '{"primary_intent": "simple_cart_add", '
        '"secondary_intents": ["item_price"], "constraints": 0, '
        '"language": "en", "confidence": 0.84}',
    ),
    # --- shortness is not unknown: two content words carry an intent
    (
        "open ah",
        '{"primary_intent": "restaurant_hours", "secondary_intents": [], '
        '"constraints": 0, "language": "en", "confidence": 0.8}',
    ),
    (
        "sweet bacha hai",
        '{"primary_intent": "item_availability", "secondary_intents": [], '
        '"constraints": 0, "language": "hi-en", "confidence": 0.85}',
    ),
    (
        "aap hi decide kar do",
        '{"primary_intent": "personalized_recommendation", '
        '"secondary_intents": [], "constraints": 0, "language": "hi", '
        '"confidence": 0.84}',
    ),
    # --- ordinary ingredient vs allergen vs regime
    (
        "does this have onion",
        '{"primary_intent": "ingredient_question", "secondary_intents": [], '
        '"constraints": 0, "language": "en", "confidence": 0.88}',
    ),
    # --- the place, not the dish
    (
        "veetilo edi manchidi",
        '{"primary_intent": "restaurant_comparison", "secondary_intents": [], '
        '"constraints": 0, "language": "te-en", "confidence": 0.82}',
    ),
    # --- suggestion vs fact about their own history
    (
        "look at my orders and tell me what im missing out on",
        '{"primary_intent": "complex_personalized_recommendation", '
        '"secondary_intents": [], "constraints": 0, "language": "en", '
        '"confidence": 0.85}',
    ),
    # --- a party with mixed needs is a search, not a plan
    (
        "दस लोगों की पार्टी जैन और नॉन वेज दोनों बजट में",
        '{"primary_intent": "complex_multi_constraint_search", '
        '"secondary_intents": [], "constraints": 3, "language": "hi", '
        '"confidence": 0.85}',
    ),
    # --- v6: an unresolvable REFERENT is not an unidentifiable OPERATION.
    # These were the largest single regression in v5 (15 cart updates called
    # `unknown`) because "it" cannot be resolved without cart state.
    (
        "make it one",
        '{"primary_intent": "simple_cart_update", "secondary_intents": [], '
        '"constraints": 0, "language": "en", "confidence": 0.87}',
    ),
    (
        "reduce it to 1",
        '{"primary_intent": "simple_cart_update", "secondary_intents": [], '
        '"constraints": 0, "language": "en", "confidence": 0.88}',
    ),
    (
        "वो वाला डाल दो",
        '{"primary_intent": "simple_cart_add", "secondary_intents": [], '
        '"constraints": 0, "language": "hi", "confidence": 0.82}',
    ),
    (
        "isme kya kya hai",
        '{"primary_intent": "ingredient_question", "secondary_intents": [], '
        '"constraints": 0, "language": "hi-en", "confidence": 0.88}',
    ),
    (
        "rate cheppu",
        '{"primary_intent": "item_price", "secondary_intents": [], '
        '"constraints": 0, "language": "te-en", "confidence": 0.85}',
    ),
    (
        "pampakandi",
        '{"primary_intent": "simple_cancellation_request", '
        '"secondary_intents": [], "constraints": 0, "language": "te-en", '
        '"confidence": 0.84}',
    ),
    # --- v6: whose clock, and where the restaurant is vs what it offers
    (
        "timings",
        '{"primary_intent": "restaurant_hours", "secondary_intents": [], '
        '"constraints": 0, "language": "en", "confidence": 0.85}',
    ),
    (
        "do you deliver to kondapur",
        '{"primary_intent": "restaurant_location", "secondary_intents": [], '
        '"constraints": 0, "language": "en", "confidence": 0.83}',
    ),
    # --- v6: a listed allergen routes to allergen_question either way round
    (
        "gluten free na",
        '{"primary_intent": "allergen_question", "secondary_intents": [], '
        '"constraints": 0, "language": "hi-en", "confidence": 0.86}',
    ),
    # --- v7: the 2-vs-3 ask boundary, as an adversarial pair.
    # v6 stated the rule in prose and the model under-counted anyway, collapsing
    # 3-ask messages onto whichever ask read as dominant — it even overrode an
    # existing few-shot to do it. Recall fell 79.2% -> 62.5% on 24 cases while
    # precision held, so the failure was counting, not eagerness.
    (
        "khula hai aur mutton biryani hai kya",
        '{"primary_intent": "item_availability", '
        '"secondary_intents": ["restaurant_hours"], "constraints": 0, '
        '"language": "hi-en", "confidence": 0.84}',
    ),
    (
        "khula hai kya mutton biryani hai aur price kya hai",
        '{"primary_intent": "ambiguous_multi_intent_request", '
        '"secondary_intents": ["item_availability", "item_price"], '
        '"constraints": 0, "language": "hi-en", "confidence": 0.86}',
    ),
    (
        "what do you recommend also is there parking and do you take cards",
        '{"primary_intent": "ambiguous_multi_intent_request", '
        '"secondary_intents": ["general_restaurant_question"], '
        '"constraints": 0, "language": "en", "confidence": 0.87}',
    ),
]

_FENCE = re.compile(r"^```(?:json)?\s*|\s*```$", re.MULTILINE)


class LLMUnavailable(RuntimeError):
    pass


class LLMClassifier:
    name = "llm"

    def __init__(self, client: httpx.AsyncClient | None = None) -> None:
        settings = get_config().classifier.get("llm", {})
        self._deployment = str(settings.get("deployment", "gpt-5-4-nano"))
        self._api_version = str(settings.get("api_version", "2024-12-01-preview"))
        self._temperature = float(settings.get("temperature", 0.0))
        self._max_tokens = int(settings.get("max_tokens", 400))
        self._timeout = float(settings.get("timeout_seconds", 20.0))
        self._allow_unknown = bool(settings.get("allow_unknown", True))

        # PROMPT CACHING. Azure caches any prefix over 1024 tokens automatically
        # and ours is ~6,000 — SYSTEM_PROMPT is built once at import with
        # `% _CATALOGUE` and FEWSHOT is a module constant, so the prefix is
        # byte-identical on every call and only the final user turn varies.
        # There is nothing to switch on; what was missing is proof it works,
        # which `_log_cache` below now supplies.
        #
        # `prompt_cache_key` does not enable caching. It biases which backend
        # node a request lands on, which raises the hit rate when traffic is
        # spread thin — exactly our shape, one message at a time across many
        # restaurants. It is documented for gpt-5.6 and later and this
        # deployment is gpt-5-4-nano, so it was held at None until tested: the
        # gpt-5 family answers an unsupported parameter with a hard 400, and a
        # classifier that 400s is worse than one that misses cache, because
        # `on_classifier_failure` is `max_capability` and every message would
        # escalate to the strongest model. Tested live 2026-08-19 — nano
        # accepts it (HTTP 200) — so routing.json now sets it. Still read from
        # config, so it can be dropped without a code change if that regresses.
        self._prompt_cache_key = settings.get("prompt_cache_key") or None

        # Cache RETENTION, which matters more here than the key does. The
        # default policy is `in_memory`, which Azure clears "within 5 to 10
        # minutes of inactivity" and always inside an hour. Our traffic is the
        # shape that punishes: one message at a time, spread thin across many
        # restaurants, with long gaps between them — so the prefix goes cold
        # repeatedly through a normal day and every cold call pays full price
        # for 6,760 tokens.
        #
        # `24h` keeps it warm for up to a day, and Azure charges the SAME rate
        # for both policies, so there is no cost trade to weigh. gpt-5.4 is on
        # the supported list for extended retention. Config-gated for the same
        # reason as the key: an unsupported value is a 400, and a 400 here
        # escalates every message to max_capability.
        self._prompt_cache_retention = settings.get("prompt_cache_retention") or None
        # The gpt-5 family rejects `max_tokens` and `temperature`.
        self._use_completion_tokens = bool(
            settings.get("uses_max_completion_tokens", True)
        )
        self._client = client

    def _url(self, endpoint: str) -> str:
        return (
            f"{endpoint.rstrip('/')}/openai/deployments/{self._deployment}"
            f"/chat/completions?api-version={self._api_version}"
        )

    def _messages(self, text: str) -> list[dict[str, str]]:
        messages = [{"role": "system", "content": SYSTEM_PROMPT}]
        for user, assistant in FEWSHOT:
            messages.append({"role": "user", "content": user})
            messages.append({"role": "assistant", "content": assistant})
        messages.append({"role": "user", "content": text})
        return messages

    def _body(self, text: str) -> dict:
        body: dict = {
            "messages": self._messages(text),
            "response_format": {"type": "json_object"},
        }
        if self._use_completion_tokens:
            body["max_completion_tokens"] = self._max_tokens
        else:
            body["max_tokens"] = self._max_tokens
            body["temperature"] = self._temperature
        if self._prompt_cache_key:
            body["prompt_cache_key"] = self._prompt_cache_key
        if self._prompt_cache_retention:
            body["prompt_cache_retention"] = self._prompt_cache_retention
        return body

    async def classify(self, text: str, language: str) -> Classification | None:
        endpoint = os.environ.get("AZURE_AI_ENDPOINT", "")
        api_key = os.environ.get("AZURE_AI_API_KEY", "")
        if not endpoint or not api_key:
            raise LLMUnavailable("AZURE_AI_ENDPOINT / AZURE_AI_API_KEY are unset")

        client = self._client
        owned = client is None
        if client is None:
            client = httpx.AsyncClient(timeout=self._timeout)

        try:
            response = await client.post(
                self._url(endpoint),
                headers={"api-key": api_key, "Content-Type": "application/json"},
                json=self._body(text),
            )
            if response.status_code != 200:
                raise LLMUnavailable(
                    f"classifier HTTP {response.status_code}: {response.text[:200]}"
                )
            payload = response.json()
            self._log_cache(payload.get("usage") or {})
            content = payload["choices"][0]["message"]["content"]
        finally:
            if owned:
                await client.aclose()

        return self._parse(content, language)

    @staticmethod
    def _log_cache(usage: dict) -> None:
        """Record how much of the prompt was served from cache.

        Caching is automatic, which is precisely why it needs watching: there
        is no setting to inspect and no error raised when it stops working. An
        edit to SYSTEM_PROMPT or FEWSHOT, a deployment swap, or traffic thin
        enough that the cache expires between messages all drop the hit rate to
        zero, and the only symptom is the invoice.

        Logged rather than raised. A missing `usage` block means an older API
        version, not a fault, and a classifier must never fail over telemetry.
        """
        prompt = usage.get("prompt_tokens")
        if not prompt:
            return
        details = usage.get("prompt_tokens_details") or {}
        cached = details.get("cached_tokens", 0)
        log.info(
            "classifier prompt=%d cached=%d (%.0f%%)",
            prompt,
            cached,
            100.0 * cached / prompt,
        )

    def _parse(self, content: str, language: str) -> Classification | None:
        """Parse defensively. A malformed label is a decline, never a crash."""
        try:
            payload = json.loads(_FENCE.sub("", (content or "").strip()))
        except (json.JSONDecodeError, AttributeError):
            log.warning("classifier returned non-JSON: %r", (content or "")[:160])
            return None
        if not isinstance(payload, dict):
            return None

        primary = self._as_intent(payload.get("primary_intent"))
        secondary = [
            i
            for i in (
                self._as_intent(x) for x in payload.get("secondary_intents") or []
            )
            if i is not None
        ]

        if primary is None:
            # No usable primary: decline rather than inventing one.
            return None
        if primary is Intent.unknown and not self._allow_unknown:
            return None

        # Primary first, then secondaries hardest-first. Deliberately NOT
        # re-sorted to put the hardest overall first: which ask dominates is
        # exactly what the model was asked to judge, and overriding that with
        # tier order is how compound messages used to lose their dominant intent.
        intents = [primary] + sorted(
            {i for i in secondary if i is not primary},
            key=lambda i: -complexity_rank(INTENT_COMPLEXITY[i]),
        )

        try:
            confidence = max(0.0, min(1.0, float(payload.get("confidence", 0.0))))
        except (TypeError, ValueError):
            confidence = 0.0
        try:
            constraints = max(0, int(payload.get("constraints", 0)))
        except (TypeError, ValueError):
            constraints = 0

        reported = str(payload.get("language") or "").strip()
        if reported in ("", "mixed"):
            reported = language

        return Classification(
            intent=primary,
            confidence=confidence,
            source="llm",
            intents=intents,
            constraint_count=constraints,
            language=reported or language,
        )

    @staticmethod
    def _as_intent(value: object) -> Intent | None:
        """Taxonomy members only. A hallucinated label is dropped, not mapped."""
        try:
            return Intent(str(value).strip())
        except (ValueError, TypeError):
            if value not in (None, "", []):
                log.info("classifier proposed unknown intent %r, dropping", value)
            return None
