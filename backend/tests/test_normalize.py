"""Normalization, language tagging, and the cheap surface signals."""

from __future__ import annotations

import pytest

from app.router.normalize import (
    count_constraints,
    detect_language,
    looks_multi_intent,
    normalize,
)


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("  Hello,  World!  ", "hello world"),
        ("ADD TWO BIRYANIS", "add two biryanis"),
        # Thousands separators are joined, not split, so "1,500" and "1500"
        # share a cache key. The rupee sign survives as a budget signal.
        ("under ₹1,500", "under ₹1500"),
        ("under ₹1500", "under ₹1500"),
        ("What's the price?", "what s the price"),
    ],
)
def test_normalize(raw, expected):
    assert normalize(raw) == expected


def test_normalize_is_idempotent():
    once = normalize("  Café  MENU!! ")
    assert normalize(once) == once


@pytest.mark.parametrize(
    "text,expected",
    [
        ("what time do you open", "en"),
        ("आप कितने बजे खुलते हैं", "hi"),
        ("మీరు ఎన్ని గంటలకు తెరుస్తారు", "te"),
        ("biryani ka price kya hai", "hi-en"),
        ("rendu chicken biryani add cheyyi", "te-en"),
        ("naku spicy kakunda something suggest cheyyi", "te-en"),
        ("", "und"),
        ("12345", "und"),
    ],
)
def test_detect_language(text, expected):
    assert detect_language(text) == expected


def test_plain_english_food_words_are_not_mistaken_for_hinglish():
    """The romanised marker list must be high-precision.

    If ordinary English tripped the Hindi markers, every message would be
    tagged hi-en and the language field would be worthless.
    """
    for text in (
        "add two chicken biryanis",
        "what should I eat tonight",
        "is the paneer tikka available",
        "show me the menu please",
    ):
        assert detect_language(text) == "en", text


@pytest.mark.parametrize(
    "text,minimum",
    [
        ("something under ₹500", 1),
        ("for 4 people", 1),
        ("veg only", 1),
        ("not spicy", 1),
        ("for 4 people, one vegetarian, not spicy, under 1500", 4),
        ("just a biryani", 0),
    ],
)
def test_count_constraints(text, minimum):
    assert count_constraints(text) >= minimum


def test_constraints_count_families_not_occurrences():
    """'veg and vegan' is one dietary constraint, not two.

    Overcounting inflates the complexity score and pushes ordinary requests
    onto expensive models.
    """
    assert count_constraints("veg and vegan options") == 1


@pytest.mark.parametrize(
    "text",
    [
        "show me the best biryani under 500, add two to my cart and tell me which one I ordered last time",
        "find the best shawarma around me, compare the top options, consider my previous orders and recommend one",
        "for 4 people, one vegetarian, under 1500",
    ],
)
def test_looks_multi_intent_true(text):
    assert looks_multi_intent(text)


@pytest.mark.parametrize(
    "text",
    ["hi", "add two biryanis", "what time do you open", "biryani ka price kya hai"],
)
def test_looks_multi_intent_false(text):
    assert not looks_multi_intent(text)
