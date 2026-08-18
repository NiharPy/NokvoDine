"""Invariants on the classifier prompt.

The prompt is the router's accuracy surface — it is where a wrong label comes
from far more often than the code is. These tests cover the three ways it has
actually gone wrong:

1. An intent with no definition. Before v5 the prompt listed 36 bare intent
   names and defined only the four cart intents, so the model was guessing at
   the meaning of 32 labels. That guessing is measurable: it turned
   `general_restaurant_question` into an uncertainty sink with 25.9% precision.

2. A few-shot that teaches a label the taxonomy does not have. A typo in a
   few-shot answer is invisible — `_as_intent` silently drops the bad label at
   runtime, so the only symptom is the model confidently emitting something
   that gets discarded.

3. A few-shot drawn from the benchmark holdout. Putting a holdout message in
   the prompt turns the primary metric into a memorisation check. This one has
   no runtime symptom at all — it just quietly inflates the score, which makes
   a test the only place it can be caught.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from app.router.classifiers.llm import FEWSHOT, SYSTEM_PROMPT, _GROUPS
from app.router.taxonomy import Intent

DATASET = (
    Path(__file__).resolve().parent / "eval" / "benchmark" / "dataset.jsonl"
)


def test_every_intent_has_a_definition():
    """A label the model has never been told the meaning of is a label it guesses."""
    defined = {intent for _, members in _GROUPS for intent, _ in members}
    assert defined == set(Intent), f"undefined: {set(Intent) - defined}"


def test_no_intent_is_defined_twice():
    """Two definitions for one intent means one of them is being ignored."""
    seen = [intent for _, members in _GROUPS for intent, _ in members]
    duplicates = {i for i in seen if seen.count(i) > 1}
    assert not duplicates, f"defined more than once: {duplicates}"


def test_every_definition_reaches_the_prompt():
    for _, members in _GROUPS:
        for intent, definition in members:
            assert intent.value in SYSTEM_PROMPT, f"{intent} missing from prompt"
            assert definition in SYSTEM_PROMPT, f"definition of {intent} missing"


@pytest.mark.parametrize("message,answer", FEWSHOT)
def test_fewshot_answers_are_valid_json_and_valid_labels(message, answer):
    """A few-shot is a worked example; a malformed one teaches malformed output."""
    payload = json.loads(answer)
    assert set(payload) == {
        "primary_intent",
        "secondary_intents",
        "constraints",
        "language",
        "confidence",
    }, f"{message!r} has the wrong keys — the model copies this shape"

    Intent(payload["primary_intent"])  # raises if not in the taxonomy
    for secondary in payload["secondary_intents"]:
        Intent(secondary)
    assert payload["primary_intent"] not in payload["secondary_intents"], (
        f"{message!r} repeats its primary intent as a secondary"
    )
    assert 0.0 <= payload["confidence"] <= 1.0
    assert payload["constraints"] >= 0


def test_fewshot_messages_are_unique():
    messages = [m for m, _ in FEWSHOT]
    duplicates = {m for m in messages if messages.count(m) > 1}
    assert not duplicates, f"duplicated few-shot messages: {duplicates}"


def _holdout_messages() -> set[str]:
    return {
        record["message"]
        for line in DATASET.read_text().splitlines()
        if line.strip()
        for record in [json.loads(line)]
        if record["split"] == "holdout"
    }


@pytest.mark.skipif(not DATASET.exists(), reason="benchmark dataset not present")
def test_no_fewshot_comes_from_the_benchmark_holdout():
    """Leakage guard. A holdout message in the prompt inflates the headline metric.

    Dev-split messages are deliberately allowed: the dev split exists to be
    learned from. The holdout is the only thing that has to stay untouched.
    """
    leaked = {m for m, _ in FEWSHOT if m in _holdout_messages()}
    assert not leaked, (
        "these few-shots are benchmark holdout messages and would turn the "
        f"primary metric into a memorisation check: {leaked}"
    )


# Words a competent classifier knows without ever seeing this benchmark. They
# appear inside DEFINITIONS ("greeting — hello, and 'is anyone there'"), not as
# worked examples, and happen to also be holdout messages in their own right.
# Removing them would make the definitions worse without making the metric more
# honest, so they are allowed by name and only by name.
_GENERIC_VOCABULARY = frozenset({"hello"})


@pytest.mark.skipif(not DATASET.exists(), reason="benchmark dataset not present")
def test_no_quoted_prose_example_comes_from_the_holdout():
    """The same guard for prose. Quoted examples leak exactly as few-shots do.

    Checked against *quoted* strings rather than by substring search: short
    holdout messages like "hai kya" occur inside longer legitimate dev-derived
    sentences, and flagging those would make this test noise instead of a guard.
    """
    quoted = set(re.findall(r'"([^"\n]{2,80})"', SYSTEM_PROMPT))
    leaked = (quoted & _holdout_messages()) - _GENERIC_VOCABULARY
    assert not leaked, (
        "these prose examples are benchmark holdout messages — replace them "
        f"with dev-split equivalents: {leaked}"
    )
