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
 * ⚠️ **AND DINE-IN IS NOT PART OF THE CHOICE (§220).** `app/cart/service.py`
 * forces the kitchen to bear a dine-in fee whatever this switch says, so a card
 * that named only delivery and collection let an owner pick "add it to the
 * diner's bill" and still pay the dine-in fee with no explanation. The note is
 * shown only to kitchens that serve tables.
 *
 * ⚠️ **SELECTING IS NOT SAVING, SINCE §220.** This used to PATCH on the click
 * itself: one tap moved the platform fee on every future order, in the
 * direction that costs the kitchen money, with nothing to cancel. The choice is
 * now local until Save — the same rule `PayStep` states about never submitting
 * a payment form on mount.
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
  const [saved, setSaved] = useState(false);

  const saved_ = pricing.fee_borne_by_restaurant;
  /**
   * The choice on screen, which is not yet the choice on the server.
   *
   * ⚠️ **THIS CARD USED TO PATCH ON THE CLICK ITSELF (§220).** One tap moved
   * the platform fee on every future order — in the only direction that costs
   * the kitchen money, with no confirmation and nothing to cancel. A radio
   * group that is also a commitment is the pattern this console avoids
   * everywhere money is involved, and `SubscriptionCard` makes the same
   * argument about not auto-submitting a payment form.
   *
   * ⚠️ AND IT IS SEEDED FROM THE PROP RATHER THAN MIRRORED INTO IT. A
   * `useEffect` syncing the two would fight the user: the parent's `onChange`
   * lands a moment after the save, and re-seeding on every render would undo a
   * selection somebody was still looking at.
   */
  const [choice, setChoice] = useState(saved_);

  const delivered = formatPaise(pricing.delivery_platform_fee_paise);
  const collected = formatPaise(pricing.takeaway_platform_fee_paise);
  const seated = formatPaise(pricing.dine_in_platform_fee_paise);
  const seatedFrom = formatPaise(pricing.dine_in_fee_from_paise);
  const borne = choice;
  const dirty = choice !== saved_;

  async function save() {
    if (!dirty || busy) return;
    setBusy(true);
    setError(null);
    setSaved(false);
    try {
      onChange(await setFeeBearer(choice));
      setSaved(true);
    } catch (err) {
      setError(
        err instanceof ApiError ? err.message : "Could not change the fee.",
      );
    } finally {
      setBusy(false);
    }
  }

  function pick(next: boolean) {
    // ⚠️ NOTHING IS SENT HERE. Selecting is free; `save` is the commitment.
    setChoice(next);
    setSaved(false);
    setError(null);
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
              onClick={() => pick(option.value)}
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

      {/* ⚠️ **THE CHOICE ABOVE DOES NOT COVER DINE-IN, AND THIS CARD USED TO BE
          SILENT ABOUT IT (§220).** `app/cart/service.py` forces the kitchen to
          bear a dine-in fee whatever the switch says — "on dine-in there is no
          choice, which is a commercial term and not a bug" — so an owner who
          picked "add it to the diner's bill" was still paying it, and nothing
          here named dine-in at all.

          ⚠️ AND IT IS HIDDEN ON A KITCHEN WITH NO TABLES. A paragraph about a
          choice you never had, for a service you do not offer, is worse than
          no paragraph. */}
      {pricing.dine_in_enabled && (
        <p className="mt-3 rounded-lg border border-black/10 bg-black/[0.02] px-3 py-2 text-xs text-neutral-600 dark:border-white/10 dark:bg-white/[0.03] dark:text-neutral-400">
          <strong className="font-medium">Dine-in is different.</strong> You
          always cover the {seated} dine-in fee — a diner at a table is never
          shown it, whichever option you choose above. It is charged{" "}
          <strong className="font-medium">once per sitting</strong>, not per
          round, and only on sittings over {seatedFrom}.
        </p>
      )}

      {/* ⚠️ SAID OUT LOUD, BECAUSE THE ALTERNATIVE READING IS THE WORRYING ONE.
          An owner switching this mid-service would reasonably wonder whether
          the bills already paid have moved. They have not: every order froze
          the answer at placement. */}
      <p className="mt-3 text-[11px] text-neutral-400">
        Applies to new orders. Orders already placed keep the fee they were
        billed with.
      </p>

      {/* ⚠️ **AN EXPLICIT SAVE, BECAUSE ONE TAP USED TO MOVE REAL MONEY
          (§220).** Clicking an option PATCHed immediately, in the direction
          that costs the kitchen the fee on every future order, with nothing to
          cancel. The button is disabled until something actually changed, so it
          cannot be used to re-send the value already stored — and `update_pricing`
          writes no audit row for a no-op anyway. */}
      <div className="mt-4 flex flex-wrap items-center gap-3">
        <button
          type="button"
          onClick={() => void save()}
          disabled={!dirty || busy}
          className="rounded-lg bg-neutral-900 px-4 py-2 text-sm font-medium text-white transition hover:bg-neutral-700 disabled:opacity-50 dark:bg-white dark:text-neutral-900 dark:hover:bg-neutral-200"
        >
          {busy ? "Saving…" : "Save"}
        </button>
        {dirty && !busy && (
          <button
            type="button"
            onClick={() => pick(saved_)}
            className="text-sm text-neutral-500 underline underline-offset-4"
          >
            Cancel
          </button>
        )}
        {/* One line, three states, and never two at once: unsaved beats saved,
            because an owner who changed their mind after saving needs to know
            the newer thing is the one not stored. */}
        {dirty ? (
          <span className="text-xs text-amber-700 dark:text-amber-300">
            Not saved yet.
          </span>
        ) : saved ? (
          <span role="status" className="text-xs text-emerald-700 dark:text-emerald-400">
            Saved.
          </span>
        ) : null}
      </div>

      {error && <p className="mt-2 text-sm text-red-600">{error}</p>}
    </section>
  );
}
