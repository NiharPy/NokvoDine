#!/usr/bin/env python3
"""Run the end-to-end cases through the real pipeline and score the cart, not the label.

    .venv/bin/python -m tests.eval.e2e.run_e2e [--concurrency 4] [--limit N]

Nothing is mocked. Each case seeds a cart in Postgres, sends its message through
the live `IntentRouter` (a real gpt-5.4-nano call) and the real
extraction/resolution/executor chain, then reads the rows back and compares them
to the expected cart.

Each case gets its own synthetic `diner_wa_id`, so cases are isolated from each
other and from real data, and every row is deleted afterwards.

The headline number is **final cart-state accuracy**. Intent accuracy is
reported alongside it rather than instead of it: a mislabelled message that
still leaves the right cart is a lesser problem than a correctly-labelled one
that does not.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from sqlalchemy import select, text  # noqa: E402

from app.cart.pipeline import CartPipeline  # noqa: E402
from app.cart.service import CartService  # noqa: E402
from app.core.db import SessionLocal  # noqa: E402
from app.models.menu import MenuItem  # noqa: E402
from app.models.restaurant import Restaurant  # noqa: E402
from app.router.service import IntentRouter  # noqa: E402
from app.router.taxonomy import INTENT_COMPLEXITY, Intent  # noqa: E402
from tests.eval.e2e.cases import CASES, Case  # noqa: E402

RESTAURANT_SLUG = "rest_demo_001"
DINER_PREFIX = "e2e_"
RESULTS = Path(__file__).with_name("results.jsonl")


async def _prepare(db, case: Case, restaurant_id: int, slugs: dict[str, int]) -> None:
    """Seed the case's starting cart directly, bypassing the pipeline.

    Deliberately not via `handle()`: the setup must be exact and must not itself
    be under test, or a failure in add would look like a failure in update.
    """
    service = CartService(db)
    for (slug, _name), qty in case.setup:
        await service.add_item(restaurant_id, _diner(case), slugs[slug], qty)


def _diner(case: Case) -> str:
    return f"{DINER_PREFIX}{case.id}"[:32]


async def _actual_cart(db, restaurant_id: int, diner: str) -> list[tuple[str, int]]:
    service = CartService(db)
    cart = await service.get_cart(restaurant_id, diner)
    if cart is None or not cart.items:
        return []
    names = {
        item.id: item.name
        for item in (
            await db.execute(
                select(MenuItem).where(
                    MenuItem.id.in_([i.menu_item_id for i in cart.items])
                )
            )
        )
        .scalars()
        .all()
    }
    return sorted((names.get(i.menu_item_id, "?"), i.quantity) for i in cart.items)


async def run_case(case: Case, router, restaurant_id: int, slugs, sem) -> dict:
    async with sem:
        diner = _diner(case)
        started = time.perf_counter()
        record: dict = {"id": case.id, "group": case.group, "message": case.message}
        try:
            async with SessionLocal() as db:
                await db.execute(
                    text("DELETE FROM carts WHERE diner_wa_id = :d"), {"d": diner}
                )
                await db.commit()
                await _prepare(db, case, restaurant_id, slugs)

                decision = await router.route(case.message)
                outcome = await CartPipeline(db).handle(
                    decision,
                    case.message,
                    restaurant_id,
                    diner,
                    confirmed=case.confirmed,
                )
                actual = await _actual_cart(db, restaurant_id, diner)

                record.update(
                    ok=True,
                    predicted_intent=decision.intent.value,
                    expected_intent=case.expect_intent,
                    effect=outcome.effect.value,
                    expected_effect=case.expect_effect,
                    command=outcome.command.kind if outcome.command else None,
                    resolution=(
                        outcome.resolution.outcome.value if outcome.resolution else None
                    ),
                    strategy=(
                        outcome.resolution.strategy if outcome.resolution else None
                    ),
                    actual_cart=actual,
                    expected_cart=case.expected_names,
                    setup_cart=sorted((n, q) for (_s, n), q in case.setup),
                    latency_ms=round((time.perf_counter() - started) * 1000, 1),
                )
        except Exception as exc:  # noqa: BLE001
            record.update(ok=False, error=f"{type(exc).__name__}: {exc}")
        finally:
            async with SessionLocal() as db:
                await db.execute(
                    text("DELETE FROM carts WHERE diner_wa_id = :d"), {"d": diner}
                )
                await db.execute(
                    text("DELETE FROM diner_sessions WHERE diner_wa_id = :d"),
                    {"d": diner},
                )
                await db.commit()
        return record


def _tier(intent: str | None) -> str | None:
    try:
        return INTENT_COMPLEXITY[Intent(intent)].value
    except (ValueError, KeyError):
        return None


def report(rows: list[dict]) -> None:
    good = [r for r in rows if r.get("ok")]
    print(f"\n{'=' * 72}\nEND-TO-END BENCHMARK — {len(rows)} cases, {len(good)} ran\n{'=' * 72}")

    def pct(n: int, d: int) -> str:
        return f"{n / d:6.1%} ({n}/{d})" if d else "     n/a"

    # 6. final cart-state accuracy — the headline
    cart_ok = [r for r in good if r["actual_cart"] == r["expected_cart"]]
    print(f"\n  FINAL CART-STATE ACCURACY   {pct(len(cart_ok), len(good))}   <-- HEADLINE")

    # 1. intent accuracy (only where the case asserts one)
    scored = [r for r in good if r["expected_intent"]]
    intent_ok = [r for r in scored if r["predicted_intent"] == r["expected_intent"]]
    print(f"  1. intent accuracy          {pct(len(intent_ok), len(scored))}")

    # 2. routing-equivalent
    equiv = [
        r for r in scored if _tier(r["predicted_intent"]) == _tier(r["expected_intent"])
    ]
    print(f"  2. routing-equivalent       {pct(len(equiv), len(scored))}")

    # 3. command extraction — right command kind for the expected effect
    want_cmd = {"MUTATED": True, "NEEDS_CONFIRMATION": True}
    cmd_cases = [r for r in good if r["expected_effect"] in want_cmd]
    cmd_ok = [r for r in cmd_cases if r["command"] is not None]
    print(f"  3. command extraction       {pct(len(cmd_ok), len(cmd_cases))}")

    # 4. referent resolution — resolved exactly when it should be
    res_cases = [r for r in good if r["resolution"] is not None]
    res_ok = [
        r
        for r in res_cases
        if (r["resolution"] == "RESOLVED") == (r["expected_effect"] == "MUTATED")
    ]
    print(f"  4. referent resolution      {pct(len(res_ok), len(res_cases))}")

    # 5. executor correctness — of the cases that DID mutate, was it right
    mutated = [r for r in good if r["effect"] == "MUTATED"]
    exec_ok = [r for r in mutated if r["actual_cart"] == r["expected_cart"]]
    print(f"  5. executor correctness     {pct(len(exec_ok), len(mutated))}")

    # 7/8. the two error directions
    should_mutate = [r for r in good if r["expected_effect"] == "MUTATED"]
    missed = [r for r in should_mutate if r["actual_cart"] == r["setup_cart"]]
    shouldnt = [r for r in good if r["expected_effect"] != "MUTATED"]
    spurious = [r for r in shouldnt if r["actual_cart"] != r["setup_cart"]]
    print(f"  7. missed mutation rate     {pct(len(missed), len(should_mutate))}")
    print(f"  8. SPURIOUS mutation rate   {pct(len(spurious), len(shouldnt))}   <-- must be 0")

    # 9. ambiguous-operation safety
    ambiguous = [r for r in good if r["group"].endswith("ambiguous") or r["group"] == "add_refuse"]
    safe = [r for r in ambiguous if r["actual_cart"] == r["setup_cart"]]
    print(f"  9. ambiguous-op safety      {pct(len(safe), len(ambiguous))}   <-- must be 100%")

    # 11. latency
    lat = sorted(r["latency_ms"] for r in good)
    if lat:
        print(
            f" 11. latency p50/p95         {lat[len(lat) // 2]:.0f}ms / "
            f"{lat[int(len(lat) * 0.95)]:.0f}ms"
        )

    print("\n  BY GROUP")
    groups: dict[str, list[dict]] = defaultdict(list)
    for r in good:
        groups[r["group"]].append(r)
    for group, rs in sorted(groups.items()):
        hits = sum(1 for r in rs if r["actual_cart"] == r["expected_cart"])
        print(f"    {group:<20} {pct(hits, len(rs))}")

    failures = [r for r in good if r["actual_cart"] != r["expected_cart"]]
    if failures:
        print(f"\n  CART MISMATCHES ({len(failures)})")
        for r in failures[:25]:
            print(
                f"    {r['id']:<26} {r['message'][:34]!r}\n"
                f"      expected {r['expected_cart']}  got {r['actual_cart']}\n"
                f"      effect={r['effect']} (wanted {r['expected_effect']}) "
                f"intent={r['predicted_intent']} resolution={r['resolution']}"
            )
        if len(failures) > 25:
            print(f"    ... and {len(failures) - 25} more")

    broken = [r for r in rows if not r.get("ok")]
    if broken:
        print(f"\n  ERRORED ({len(broken)})")
        for r in broken[:10]:
            print(f"    {r['id']}: {r['error']}")

    print(f"\n  intent confusions: {Counter((r['expected_intent'], r['predicted_intent']) for r in scored if r not in intent_ok).most_common(8)}")


async def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--concurrency", type=int, default=4)
    parser.add_argument("--limit", type=int, default=0)
    args = parser.parse_args()

    cases = CASES[: args.limit] if args.limit else CASES

    async with SessionLocal() as db:
        restaurant = (
            await db.execute(
                select(Restaurant).where(Restaurant.slug == RESTAURANT_SLUG)
            )
        ).scalar_one()
        slugs = {
            item.slug: item.id
            for item in (
                await db.execute(
                    select(MenuItem).where(MenuItem.restaurant_id == restaurant.id)
                )
            )
            .scalars()
            .all()
        }

    router = IntentRouter()
    sem = asyncio.Semaphore(args.concurrency)
    print(f"running {len(cases)} end-to-end cases (concurrency={args.concurrency})…")

    started = time.perf_counter()
    rows: list[dict] = []
    tasks = [
        asyncio.create_task(run_case(c, router, restaurant.id, slugs, sem))
        for c in cases
    ]
    for coro in asyncio.as_completed(tasks):
        rows.append(await coro)
        if len(rows) % 25 == 0:
            print(f"  {len(rows)}/{len(cases)}  {len(rows) / (time.perf_counter() - started):.1f}/s")

    order = {c.id: i for i, c in enumerate(cases)}
    rows.sort(key=lambda r: order.get(r["id"], 0))
    RESULTS.write_text(
        "\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n"
    )
    report(rows)
    print(f"\n  wrote {RESULTS.name} in {time.perf_counter() - started:.0f}s")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
