"use client";

import {
  SELF_DELIVERY_FEE_CAP_RUPEES,
  type DeliveryMode,
  type Draft,
} from "./draft";
import { Choice, Fields, Text } from "./fields";

/**
 * What the diner pays, and who carries the food.
 *
 * ⚠️ THE DELIVERY QUESTION IS ASKED ONCE, AS THREE ANSWERS. `self_delivery` and
 * `flat_delivery_fee` are two independent booleans on the model with genuinely
 * different meanings — one switches the courier router OFF, the other leaves it
 * on and has the restaurant absorb the gap to the courier's real quote. Offered
 * as two toggles, a rep can set both, which describes nothing. Offered as three
 * sentences, the fourth state cannot be expressed and each option says out loud
 * who is paying.
 */

const MODES: { value: DeliveryMode; title: string; detail: string }[] = [
  {
    value: "courier_actual",
    title: "A NOKVO courier — the diner pays what it costs",
    detail:
      "The fee below is what the cart shows. If the courier quotes more, the diner is asked to confirm the real price. Honest, and it tracks distance. This is the default.",
  },
  {
    value: "courier_flat",
    title: "A NOKVO courier — the restaurant absorbs the difference",
    detail:
      "The diner always pays the fee below, whatever the courier charged. The gap is a subsidy the restaurant is choosing to pay, and it shows up per order on their console.",
  },
  {
    value: "own_rider",
    title: "Their own rider",
    detail:
      "No courier is quoted or booked at all. Only pick this if the kitchen has somebody on a bike — it cannot be decided per order.",
  },
];

export default function MoneyStep({
  draft,
  set,
}: {
  draft: Draft;
  set: <K extends keyof Draft>(key: K, value: Draft[K]) => void;
}) {
  const ownRider = draft.delivery_mode === "own_rider";

  return (
    <Fields>
      <Choice
        label="Who delivers, and who pays for it"
        value={draft.delivery_mode}
        onChange={(value) => set("delivery_mode", value)}
        options={MODES}
      />

      {ownRider ? (
        /* ⚠️ ASKED, NOT DEFAULTED, AND THE STEP REFUSES TO CONTINUE WITHOUT IT.
           `self_delivery_fee_paise` is nullable because NULL means "never
           configured" and 0 means "free delivery, deliberately" — a real
           choice that must not be re-asked forever. That distinction only
           holds if somebody answers once, here. */
        <Text
          label="What they charge for their own rider"
          value={draft.self_delivery_fee}
          onChange={(value) => set("self_delivery_fee", value)}
          placeholder="₹20"
          numeric
          hint={`0 for free delivery. Capped at ₹${SELF_DELIVERY_FEE_CAP_RUPEES} — they aren't paying an aggregator, so this is bounded on purpose.`}
        />
      ) : (
        <Text
          label="Delivery fee"
          value={draft.delivery_fee}
          onChange={(value) => set("delivery_fee", value)}
          placeholder="₹39"
          numeric
          hint={
            draft.delivery_mode === "courier_flat"
              ? "What the diner always pays. Anything the courier charges above this comes out of the restaurant's margin."
              : "What the cart shows before a courier has quoted."
          }
        />
      )}

      <Text
        numeric
        label="Minimum order"
        value={draft.min_order}
        onChange={(value) => set("min_order", value)}
        placeholder="₹200"
      />

      <Text
        numeric
        label="Tax rate"
        value={draft.tax_rate}
        onChange={(value) => set("tax_rate", value)}
        placeholder="0.05"
        hint="A fraction, not a percentage — 0.05 for 5%."
      />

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
