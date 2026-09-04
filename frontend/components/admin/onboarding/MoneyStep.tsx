"use client";

import {
  SELF_DELIVERY_FEE_CAP_RUPEES,
  type DeliveryMode,
  type Draft,
} from "./draft";
import { Choice, Fields, Text } from "./fields";

/**
 * Who carries the food, and what the kitchen owes before it can.
 *
 * ⚠️ THE TAX RATE AND THE MINIMUM ORDER ARE GONE FROM THIS STEP. GST on
 * restaurant supply is 5%, full stop — `Restaurant.GST_RATE` is the one
 * definition and the column now defaults to it, so nothing is typed and nothing
 * can be typo'd onto a filed tax invoice. A minimum order is not a decision
 * anybody needs to make in front of a rep; the column defaults to 0, which
 * already means "no minimum", and the settings page can set one later.
 *
 * ⚠️ AND THE DELIVERY QUESTION IS BINARY NOW. It was briefly three-way; the
 * middle option — a courier with the restaurant absorbing the difference —
 * is a subsidy (README §51) and not something to sign a kitchen up to on a form
 * they are trying to get through. It stays reachable by PATCH.
 */

const MODES: { value: DeliveryMode; title: string; detail: string }[] = [
  {
    value: "pidge",
    title: "NOKVO's delivery partner",
    detail:
      "Pidge carries the food and prices each trip; the diner pays what was quoted, so there is no fee to set here. Pidge deducts from the restaurant's own Pidge wallet the moment an order is placed — an empty wallet does not book.",
  },
  {
    value: "in_house",
    title: "Their own rider",
    detail:
      "No courier is quoted or booked at all, and no wallet is involved. Only pick this if the kitchen has somebody on a bike — it is a restaurant-level setting, not a per-order one.",
  },
];

export default function MoneyStep({
  draft,
  set,
}: {
  draft: Draft;
  set: <K extends keyof Draft>(key: K, value: Draft[K]) => void;
}) {
  const inHouse = draft.delivery_mode === "in_house";

  return (
    <Fields>
      <Choice
        label="Who delivers"
        value={draft.delivery_mode}
        onChange={(value) => set("delivery_mode", value)}
        options={MODES}
      />

      {inHouse ? (
        /* ⚠️ ASKED, NOT DEFAULTED, AND THE STEP REFUSES TO CONTINUE WITHOUT IT.
           `self_delivery_fee_paise` is nullable because NULL means "never
           configured" and 0 means "free delivery, deliberately" — a real choice
           that must not be re-asked forever. That distinction only holds if
           somebody answers once, here. */
        <Text
          numeric
          label="What they charge for their own rider"
          value={draft.self_delivery_fee}
          onChange={(value) => set("self_delivery_fee", value)}
          placeholder="₹20"
          hint={`0 for free delivery. Capped at ₹${SELF_DELIVERY_FEE_CAP_RUPEES} — they aren't paying an aggregator, so this is bounded on purpose.`}
        />
      ) : (
        /* ⚠️ NOT A TOP-UP FORM, AND IT CANNOT BE ONE HERE. The restaurant does
           not exist until the last step, and both funding routes
           (`/api/wallet/topup`, `/api/delivery/partner`) are tenant-scoped — so
           there is nothing to attach money or credentials to yet. Worse, Pidge
           publishes no recharge API at all (README §73.1): its wallet is topped
           up on Pidge's own dashboard and nothing here can automate it. So this
           states the obligation rather than pretending to discharge it. */
        <div className="sm:col-span-2 rounded-lg border border-amber-500/40 bg-amber-50 p-4 text-sm text-amber-900 dark:bg-amber-950/25 dark:text-amber-200">
          <p className="font-medium">This kitchen cannot deliver until its Pidge wallet has money in it.</p>
          <p className="mt-2">
            Pidge charges at the moment an order is placed and refuses to book
            against an empty wallet, so an unfunded restaurant looks connected
            and then fails on its first order. Nothing on this screen can top it
            up — Pidge has no recharge API, and the restaurant does not exist
            yet.
          </p>
          <p className="mt-2">
            Finish onboarding, then set the Pidge account up from the
            restaurant&apos;s <strong>Delivery</strong> page and have the owner
            fund it from their own Pidge dashboard.
          </p>
        </div>
      )}

      <Text
        numeric
        label="Time to accept an order (minutes)"
        value={draft.acceptance_sla_minutes}
        onChange={(value) => set("acceptance_sla_minutes", value)}
        placeholder="20"
        hint="After this the order is auto-cancelled. A slow kitchen should raise it — this timer destroys real orders, so it is theirs to set, not ours. Defaults to 20."
      />

      <Text
        numeric
        label="Orders at once"
        value={draft.max_concurrent_orders}
        onChange={(value) => set("max_concurrent_orders", value)}
        placeholder="0"
        hint="How many live orders the kitchen will hold before refusing more. 0 means no limit, which is the default."
      />
    </Fields>
  );
}
