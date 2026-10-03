"use client";

import { useState } from "react";

import { ApiError, setFeeBearer, type PricingSettings } from "@/lib/api";
import { formatPaise } from "@/lib/money";

/**
 * Who pays NOKVO's per-order fee: the diner, or this kitchen.
 *
 * ⚠️ **THE TWO OPTIONS ARE SPELLED OUT AS WHAT THEY COST, NOT AS A TOGGLE
 * LABEL.** "Bear the fee" is a sentence an owner can agree to without noticing
 * it is a fee off every order they take — so each option states its own
 * consequence in the diner's terms and the kitchen's. A switch that quietly
 * moves money should read like a decision, not a preference.
 *
 * ⚠️ **AND THE FIGURES COME FROM THE SERVER.** Both are on the response
 * precisely so this file does not keep its own ₹7.50; they appear in a signed
 * pricing sheet, and a frontend copy that drifts is a billing dispute.
 *
 * ⚠️ **BOTH FIGURES ARE NAMED, AND THE CHOICE STILL APPLIES TO BOTH.** §187
 * made a collection cheaper, so "NOKVO charges ₹7.50 per order" became false of
 * every order a diner collects. Printing one number and letting an owner
 * discover the other on a payout statement is the version of this card that
 * causes a support call. What is NOT split is who pays: one answer for the
 * kitchen, across both modes — see `app/models/restaurant.py`.
 *
 * Same conventions as the rest of this console: plain `useState`, no optimistic
 * updates — the server's answer is what renders.
 */

export default function FeeCard({
  pricing,
  onChange,
}: {
  pricing: PricingSettings;
  onChange: (updated: PricingSettings) => void;
}) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const delivered = formatPaise(pricing.delivery_platform_fee_paise);
  const collected = formatPaise(pricing.takeaway_platform_fee_paise);
  const borne = pricing.fee_borne_by_restaurant;

  async function choose(next: boolean) {
    if (next === borne || busy) return;
    setBusy(true);
    setError(null);
    try {
      onChange(await setFeeBearer(next));
    } catch (err) {
      setError(
        err instanceof ApiError ? err.message : "Could not change the fee.",
      );
    } finally {
      setBusy(false);
    }
  }

  const options = [
    {
      value: false,
      title: "Add it to the diner's bill",
      detail: `Diners see the platform fee as its own line and pay it — ${delivered} on a delivery, ${collected} on a collection. Your payout is the full value of the food.`,
    },
    {
      value: true,
      title: "We'll cover it",
      detail: `Diners are never charged or shown the fee. ${delivered} comes out of your payout on a delivery, ${collected} on a collection.`,
    },
  ];

  return (
    <section className="rounded-xl border border-black/10 p-5 dark:border-white/10">
      <h2 className="font-semibold">Platform fee</h2>
      <p className="mt-2 text-sm text-neutral-500">
        NOKVO charges {delivered} on an order you deliver and {collected} on one
        the diner collects. Choose who pays it.
      </p>

      <div className="mt-4 grid gap-3 sm:grid-cols-2">
        {options.map((option) => {
          const active = option.value === borne;
          return (
            <button
              key={String(option.value)}
              onClick={() => void choose(option.value)}
              disabled={busy}
              aria-pressed={active}
              className={`rounded-lg border p-3.5 text-left transition disabled:opacity-60 ${
                active
                  ? "border-neutral-900 bg-black/[0.03] dark:border-white dark:bg-white/[0.06]"
                  : "border-black/10 hover:border-black/30 dark:border-white/15 dark:hover:border-white/40"
              }`}
            >
              <span className="flex items-center gap-2">
                <span
                  className={`flex h-4 w-4 shrink-0 items-center justify-center rounded-full border ${
                    active
                      ? "border-neutral-900 dark:border-white"
                      : "border-black/25 dark:border-white/30"
                  }`}
                >
                  {active && (
                    <span className="block h-2 w-2 rounded-full bg-neutral-900 dark:bg-white" />
                  )}
                </span>
                <span className="text-sm font-medium">{option.title}</span>
              </span>
              <span className="mt-1.5 block text-xs leading-relaxed text-neutral-500">
                {option.detail}
              </span>
            </button>
          );
        })}
      </div>

      {/* ⚠️ SAID OUT LOUD, BECAUSE THE ALTERNATIVE READING IS THE WORRYING ONE.
          An owner switching this mid-service would reasonably wonder whether
          the bills already paid have moved. They have not: every order froze
          the answer at placement. */}
      <p className="mt-3 text-[11px] text-neutral-400">
        Applies to new orders. Orders already placed keep the fee they were
        billed with.
      </p>

      {error && <p className="mt-2 text-sm text-red-600">{error}</p>}
    </section>
  );
}
