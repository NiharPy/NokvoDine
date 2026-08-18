"""The extractor's output filter — the layer that assumes the model misbehaves.

The prompt asks for strict JSON from a closed vocabulary and will sometimes be
ignored: the same run-to-run variance measured on the classifier (19% of labels
change between identical runs) applies here. So compliance is filtered, not
trusted, and these tests exercise the filter with output a model actually
produces — fenced, prefaced, malformed, over-confident, and invented.
"""

from __future__ import annotations

import pytest

from app.taste.extract import MAX_NODES, MIN_CONFIDENCE, PreferenceExtractor


@pytest.fixture
def parse():
    return PreferenceExtractor.__new__(PreferenceExtractor)._parse


def test_a_clean_array_is_accepted(parse):
    assert parse('[{"node":"veg","polarity":"likes","confidence":0.95}]') == [
        {"node": "veg", "polarity": "likes", "confidence": 0.95}
    ]


def test_a_markdown_fence_is_tolerated(parse):
    """Format tolerance, not content tolerance. Models fence JSON despite being
    told not to, and rejecting the answer over a backtick helps nobody."""
    raw = 'Sure!\n```json\n[{"node":"mild","polarity":"likes","confidence":0.9}]\n```'
    assert parse(raw) == [{"node": "mild", "polarity": "likes", "confidence": 0.9}]


def test_an_invented_concept_is_dropped(parse):
    raw = '[{"node":"quantum-tikka","polarity":"likes","confidence":0.99}]'
    assert parse(raw) == []


def test_an_allergen_is_refused_even_at_full_confidence(parse):
    """The extractor may not form a medical belief. An LLM reading "I had a bad
    reaction to the prawn curry" must not write an allergen node."""
    raw = '[{"node":"peanut","polarity":"avoids","confidence":1.0}]'
    assert parse(raw) == []


def test_low_confidence_is_dropped(parse):
    raw = f'[{{"node":"creamy","polarity":"likes","confidence":{MIN_CONFIDENCE - 0.01}}}]'
    assert parse(raw) == []


def test_output_is_bounded(parse):
    """A single WhatsApp message does not contain eight preferences; a model
    that returns eight is confabulating."""
    raw = "[" + ",".join(
        f'{{"node":"{k}","polarity":"likes","confidence":0.9}}'
        for k in ("veg", "mild", "creamy", "paneer", "biryani", "rich", "tangy")
    ) + "]"
    assert len(parse(raw)) <= MAX_NODES


@pytest.mark.parametrize(
    "raw",
    [
        "", "   ", "I could not determine any preferences.",
        "[{broken json", "[[[", "null", '{"node":"veg"}',
        '[{"node":"veg","confidence":"very high"}]',
        "[42, true, null]",
    ],
)
def test_junk_yields_nothing_rather_than_raising(parse, raw):
    """Every failure mode collapses to "no preference learned from this
    message" — a state the whole feature already handles, because it is the
    state every diner starts in."""
    assert parse(raw) == []


def test_polarity_defaults_to_likes_when_absent_or_odd(parse):
    raw = '[{"node":"creamy","polarity":"adores","confidence":0.9}]'
    assert parse(raw)[0]["polarity"] == "likes"


def test_avoids_is_preserved(parse):
    raw = '[{"node":"mushroom","polarity":"avoids","confidence":0.9}]'
    assert parse(raw)[0]["polarity"] == "avoids"


def test_confidence_is_clamped(parse):
    raw = '[{"node":"veg","polarity":"likes","confidence":7.5}]'
    assert parse(raw)[0]["confidence"] == 1.0


def test_aliases_are_accepted_from_the_model(parse):
    """A model answering "cottage cheese" meant paneer. Folding it is not
    tolerance of invention — the concept is in the vocabulary either way."""
    raw = '[{"node":"cottage cheese","polarity":"likes","confidence":0.9}]'
    assert parse(raw) == [{"node": "paneer", "polarity": "likes", "confidence": 0.9}]


async def test_empty_input_never_reaches_a_model():
    """A blank message is not worth a network call."""
    class Exploding:
        async def complete(self, *_a, **_k):
            raise AssertionError("should not have been called")

    extractor = PreferenceExtractor(Exploding())
    assert await extractor.extract("") == []
    assert await extractor.extract("   ") == []


async def test_a_model_outage_yields_no_preference_rather_than_an_error():
    """This runs off a queue, so an outage costs a delayed edge and nothing
    else — but it must not park the signal as failed either."""
    class Broken:
        async def complete(self, *_a, **_k):
            raise RuntimeError("azure is down")

    assert await PreferenceExtractor(Broken()).extract("I'm vegetarian") == []
