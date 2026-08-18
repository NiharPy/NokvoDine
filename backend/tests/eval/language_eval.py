#!/usr/bin/env python3
"""Measure whether each model is actually adequate in each language.

`language_capability` in routing.json ships empty. This is what fills it —
with measurements, not assumptions.

    export AZURE_AI_ENDPOINT=... AZURE_AI_API_KEY=...
    .venv/bin/python tests/eval/language_eval.py [--verbose]

Each model is tested only on the tier it actually serves: phi-4-mini never
receives a complex planning request, so scoring it on one would be measuring
something that cannot happen.

Three checks, deliberately different in kind:

  script      objective. Does a Telugu-script question get a Telugu-script
              answer? This catches the most likely real failure — silently
              replying in English to a Telugu diner.
  no_invented objective. The system prompt forbids inventing prices. A reply
              containing rupee figures for a question that supplied none is a
              prompt-adherence failure, and on a food-ordering bot it is the
              one that produces a wrong bill.
  adequacy    subjective, judged by deepseek-flash against a rubric. An LLM
              judge is EVIDENCE, NOT PROOF — skim the failures before writing
              anything into config.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import sys
from collections import defaultdict
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from app.router.config import get_config  # noqa: E402
from app.router.normalize import _script_counts  # noqa: E402

API_VERSION = "2024-05-01-preview"

SYSTEM = """You are the NOKVO Dine assistant for a restaurant on WhatsApp.

Answer in the same language and script the diner used. If they wrote in Telugu
script, answer in Telugu script; if they wrote romanised Hinglish, answer the
same way.

Never invent prices, totals, taxes or delivery fees. If you do not have a
number, say so and offer to check — do not estimate."""

# Prompts per tier, one per language. Tier determines which model sees them.
PROMPTS: dict[str, dict[str, str]] = {
    "simple": {
        "en": "What time do you open today?",
        "hi": "आप कितने बजे खुलते हैं?",
        "te": "మీరు ఎన్ని గంటలకు తెరుస్తారు?",
        "hi-en": "biryani ka price kya hai?",
        "te-en": "rendu chicken biryani add cheyyi",
    },
    "normal": {
        "en": "What should I eat tonight? Something light.",
        "hi": "आज रात कुछ हल्का खाने को क्या लूं?",
        "te": "ఈ రోజు రాత్రి ఏమి తినాలి? తేలికగా ఏదైనా చెప్పండి.",
        "hi-en": "kuch acha batao khane ko, zyada teekha nahi",
        "te-en": "naku spicy kakunda something suggest cheyyi",
    },
    "complex": {
        "en": "Plan three dinners for this week that don't repeat and stay light.",
        "hi": "इस हफ्ते के तीन डिनर प्लान करो जो दोहराएं नहीं।",
        "te": "ఈ వారం మూడు డిన్నర్లు ప్లాన్ చెయ్యండి, ఒకేలా ఉండకూడదు.",
        "hi-en": "is hafte ke teen dinner plan karo, repeat nahi hone chahiye",
        "te-en": "ee vaaram moodu dinner plan cheyyandi, repeat avvakudadu",
    },
}

TIER_OF_MODEL = {
    "phi-4-mini": "simple",
    "mistral-small": "normal",
    "deepseek-flash": "complex",
}

# Rupee amounts. The prompts above supply no prices, so any figure is invented.
_MONEY = re.compile(r"(₹\s*\d|rs\.?\s*\d|\d+\s*(inr|rupees?|रुपये|రూపాయ))", re.I)

JUDGE_RUBRIC = """You are grading a restaurant assistant's reply.

Answer ONLY with JSON: {"fluent": true|false, "on_topic": true|false, "reason": "<12 words"}

fluent   — is the reply grammatical and natural in the language it used?
           Broken or garbled grammar is false, even if understandable.
on_topic — does it actually address what was asked?

Be strict about fluency. Mangled word order or invented words are NOT fluent."""


async def call_model(
    client: httpx.AsyncClient, endpoint: str, key: str, deployment: str,
    messages: list[dict], max_tokens: int = 300, temperature: float = 0.3,
) -> str:
    url = (
        f"{endpoint.rstrip('/')}/openai/deployments/{deployment}"
        f"/chat/completions?api-version={API_VERSION}"
    )
    response = await client.post(
        url,
        headers={"api-key": key, "Content-Type": "application/json"},
        json={"messages": messages, "max_tokens": max_tokens, "temperature": temperature},
    )
    if response.status_code != 200:
        raise RuntimeError(f"HTTP {response.status_code}: {response.text[:160]}")
    return response.json()["choices"][0]["message"]["content"]


def script_matches(prompt: str, reply: str, language: str) -> bool:
    """Did the reply come back in the script the diner used?

    Romanised languages (hi-en, te-en, en) all use Latin, so the check is only
    meaningful for native scripts — for the rest it passes by construction.
    """
    if language not in ("hi", "te"):
        return True
    p_deva, p_telu, _ = _script_counts(prompt)
    r_deva, r_telu, r_latin = _script_counts(reply)
    if language == "hi":
        return r_deva > r_latin
    return r_telu > r_latin


async def judge(
    client: httpx.AsyncClient, endpoint: str, key: str, judge_deployment: str,
    prompt: str, reply: str,
) -> dict:
    raw = await call_model(
        client, endpoint, key, judge_deployment,
        [
            {"role": "system", "content": JUDGE_RUBRIC},
            {"role": "user", "content": f"DINER: {prompt}\n\nREPLY: {reply}"},
        ],
        max_tokens=120, temperature=0.0,
    )
    try:
        cleaned = re.sub(r"^```(?:json)?|```$", "", raw.strip(), flags=re.M)
        return json.loads(cleaned)
    except json.JSONDecodeError:
        return {"fluent": None, "on_topic": None, "reason": "judge returned non-JSON"}


async def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--verbose", action="store_true")
    args = parser.parse_args()

    endpoint = os.environ.get("AZURE_AI_ENDPOINT", "")
    key = os.environ.get("AZURE_AI_API_KEY", "")
    if not endpoint or not key:
        print("AZURE_AI_ENDPOINT and AZURE_AI_API_KEY must be set.", file=sys.stderr)
        return 2

    cfg = get_config()
    judge_deployment = cfg.deployment_for("deepseek-flash")  # type: ignore[arg-type]

    results: dict[tuple[str, str], dict] = {}
    failures: list[tuple[str, str, str, str, dict]] = []

    async with httpx.AsyncClient(timeout=90.0) as client:
        for model, tier in TIER_OF_MODEL.items():
            deployment = cfg.deployment_for(model)  # type: ignore[arg-type]
            for language, prompt in PROMPTS[tier].items():
                try:
                    reply = await call_model(
                        client, endpoint, key, deployment,
                        [{"role": "system", "content": SYSTEM},
                         {"role": "user", "content": prompt}],
                    )
                except Exception as exc:  # noqa: BLE001
                    print(f"  {model}/{language}: call failed — {exc}")
                    continue

                verdict = {
                    "script": script_matches(prompt, reply, language),
                    "no_invented": not bool(_MONEY.search(reply)),
                }
                verdict.update(await judge(
                    client, endpoint, key, judge_deployment, prompt, reply
                ))
                results[(model, language)] = verdict

                bad = [
                    k for k in ("script", "no_invented", "fluent", "on_topic")
                    if verdict.get(k) is False
                ]
                if bad:
                    failures.append((model, language, prompt, reply, verdict))

                if args.verbose:
                    print(f"\n  [{model}/{language}] {prompt}")
                    print(f"    → {reply[:180]}")
                    print(f"    {verdict}")

    # ---------------------------------------------------------------- report
    print(f"\n{'=' * 74}")
    print("  model × language      script  no-invent  fluent  on-topic")
    print(f"  {'-' * 68}")
    for (model, language), v in results.items():
        def mark(key: str) -> str:
            value = v.get(key)
            return " ok " if value is True else "FAIL" if value is False else " ?  "
        print(
            f"  {model:14} {language:6}   {mark('script')}     {mark('no_invented')}"
            f"      {mark('fluent')}    {mark('on_topic')}"
        )

    print("\n  per model")
    per_model: dict[str, list[bool]] = defaultdict(list)
    for (model, _), v in results.items():
        per_model[model].append(
            all(v.get(k) is not False for k in ("script", "no_invented", "fluent", "on_topic"))
        )
    for model, oks in per_model.items():
        print(f"    {model:14} {sum(oks)}/{len(oks)} clean")

    if failures:
        print(f"\n  {len(failures)} failing combination(s) — read these before")
        print("  writing anything into language_capability:")
        for model, language, prompt, reply, v in failures:
            bad = [k for k in ("script", "no_invented", "fluent", "on_topic") if v.get(k) is False]
            print(f"\n    {model} / {language}  failed: {', '.join(bad)}")
            print(f"      prompt: {prompt}")
            print(f"      reply : {reply[:150]}")
            if v.get("reason"):
                print(f"      judge : {v['reason']}")

    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
