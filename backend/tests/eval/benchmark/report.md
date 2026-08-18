ROUTING EVALUATION
==================

Total tests: 1500
Capability ladder: mistral-small < deepseek-flash < nano
Tiers: simple=mistral-small, normal=deepseek-flash, complex=nano

Overall intent accuracy : 70.7%  (1061/1500)
UNSEEN intent accuracy  : 66.8%  (881/1319)   <-- PRIMARY
Holdout (20%)           : 73.5%  (225/306)
Holdout AND unseen      : 69.9%  (188/269)
Routing-equivalent acc  : 84.1%   (same tier -> same model; NOT a substitute for exact accuracy)
Critical-intent accuracy: 78.9%   (cart / price / availability / cancel / modify)
Capability floor honoured: 99.0%   (never served below the intent's tier)
Exact tier-model match  : 49.8%   (escalation counts as a mismatch here — see note)
Complexity field correct: 84.1%

  NOTE (harness): 'exact tier-model match' is NOT an error rate. Any
  legitimate escalation moves the model off the intent's tier model, so
  this number falls as escalation rises. 'Capability floor honoured' is
  the metric that actually tests routing correctness.

Languages (authored label):
  en     79.9%  (266/333)
  hi     71.0%  (184/259)
  hi-en  67.3%  (181/269)
  mx     63.6%  (68/107)
  te     73.9%  (193/261)
  te-en  62.4%  (169/271)
  INDIC  68.1%  (795/1167)

Tiers (expected complexity):
  simple   77.8%  (642/825)
  normal   66.7%  (286/429)
  complex  54.1%  (133/246)
  unknown  64.3%  (54/84)   <-- LABEL accuracy
           96.4%  (81/84)   <-- ROUTED to floor (nano), which is the behaviour that matters


Classifier failure rate :  0.0%  (0)   <-- infra/quota, NOT accuracy; excluded from unknown precision

Unknown detection, model rejections only (target: precision >95%, recall >90%):
  precision  60.0%  (54/90 predicted-unknown were truly unknown)
  recall     64.3%  (54/84 true unknowns caught)
  over-unknown: 36 classifiable messages wrongly rejected

Critical groups:
  cart             74.5%  (120/161)
  price            86.8%  (59/68)
  availability     66.2%  (45/68)
  hours            96.6%  (57/59)
  recommendations  61.3%  (130/212)
  order_status     60.7%  (34/56)
  cancellation     83.3%  (40/48)
  previous_order   61.9%  (52/84)
  multi_intent     33.3%  (8/24)

Difficulty:
  easy     75.1%  (467/622)
  medium   69.6%  (426/612)
  hard     63.2%  (168/266)

Escalation analysis:
  escalated              : 51.2%  (768)
  justified escalation   : 100.0%  (768)
  unnecessary escalation :  0.0%  (0)
  under-escalation       :  7.9%  (118 wrong AND not escalated)
  never routed below tier: 99.0%

Confidence calibration (accuracy within each band):
  [0.00,0.30)  n=   4  mean_conf=0.20  acc=0.50  gap=-0.30
  [0.30,0.60)  n= 316  mean_conf=0.47  acc=0.30  gap=+0.17  <-- OVERCONFIDENT
  [0.60,0.85)  n= 621  mean_conf=0.71  acc=0.68  gap=+0.02
  [0.85,0.95)  n= 317  mean_conf=0.89  acc=0.94  gap=-0.05
  [0.95,1.01)  n= 242  mean_conf=0.98  acc=1.00  gap=-0.01

Model distribution (what actually got selected):
  mistral-small    23.6%  (354)
  deepseek-flash   31.1%  (466)
  nano             45.3%  (680)
  mean capability rank: 1.22 (0=mistral-small .. 2=nano)

Classifier tier that answered:
  llm        87.1%  (1306)
  fastpath   12.1%  (181)
  embedding   0.9%  (13)

Latency: p50 2063ms  p95 2591ms  p99 2882ms

TARGET STATUS:
  Overall intent >=97%      70.7%   FAIL
  Unseen >=95%              66.8%   FAIL
  Indic >=95%               68.1%   FAIL
  Cart >=98%                74.5%   FAIL
  Price >=98%               86.8%   FAIL
  Unknown routing >=95%     96.4%   PASS
  Unknown precision >=95%   60.0%   FAIL
  Unknown recall >=90%      64.3%   FAIL
  Critical intents >=95%    78.9%   FAIL
  Tenglish >=90%            62.4%   FAIL

FAILURE PATTERNS:
  same_tier_confusion         152  (34.6% of misses)
  transliteration              67  (15.3% of misses)
  language_comprehension       45  (10.3% of misses)
  short_message_ambiguity      42  ( 9.6% of misses)
  over_unknown                 36  ( 8.2% of misses)
  code_switching               31  ( 7.1% of misses)
  unknown_handling             30  ( 6.8% of misses)
  multi_intent_handling        17  ( 3.9% of misses)
  other                        12  ( 2.7% of misses)
  confidence_calibration        7  ( 1.6% of misses)

10 WEAKEST INTENTS (min 8 cases):
  complex_reasoning_request              17.4%  (4/23)
  customer_preference_based_request      18.5%  (5/27)
  complex_personalized_recommendation    21.7%  (5/23)
  ambiguous_multi_intent_request         33.3%  (8/24)
  restaurant_comparison                  36.0%  (9/25)
  reorder_request                        42.4%  (14/33)
  menu_comparison                        43.5%  (10/23)
  simple_confirmation                    44.9%  (22/49)
  personalized_recommendation            46.4%  (13/28)
  complex_multi_constraint_search        47.8%  (11/23)

10 WEAKEST LANGUAGE x CATEGORY COMBINATIONS (min 8 cases):
  mx     / complex            28.6%  (4/14)
  en     / multi_intent       40.0%  (4/10)
  hi     / complex            42.9%  (12/28)
  hi-en  / complex            42.9%  (12/28)
  te-en  / complex            42.9%  (12/28)
  hi-en  / unknown            46.2%  (6/13)
  mx     / normal             53.3%  (8/15)
  te-en  / normal             56.8%  (42/74)
  te     / complex            57.1%  (16/28)
  te     / unknown            58.3%  (7/12)
