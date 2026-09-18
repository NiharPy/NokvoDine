"use client";

import { SELF_DELIVERY_PER_KM_CAP_RUPEES, type Draft } from "./draft";
import { Fields, Text } from "./fields";
import BankFields from "../BankFields";

/**
 * Who carries the food, and what the kitchen charges to do it.
 *
 * ⚠️ THE TAX RATE AND THE MINIMUM ORDER ARE GONE FROM THIS STEP. GST on
 * restaurant supply is 5%, full stop — `Restaurant.GST_RATE` is the one
 * definition and the column now defaults to it, so nothing is typed and nothing
 * can be typo'd onto a filed tax invoice. A minimum order is not a decision
 * anybody needs to make in front of a rep; the column defaults to 0, which
 * already means "no minimum", and the settings page can set one later.
 *
 * ⚠️ AND THE DELIVERY QUESTION IS GONE ENTIRELY (README §145). It was a
 * three-way, then binary, and is now not a question: NOKVO Dine has no couriers
 * in rotation, so the restaurant's own rider carries every order. A radio group
 * with one option is a worse version of a sentence — it implies a choice that
 * is not there and invites a rep to hunt for the other one. So this states what
 * happens and asks only for the number that follows from it.
 *
 * ⚠️ THE COURIER FUNDING WARNING IS GONE WITH IT. It told a rep the kitchen
 * could not deliver until its courier wallet had money in it; that is no longer
 * true of any restaurant, and a warning that is no longer true is worse than no
 * warning.
 *
 * ⚠️ THE ONE NUMBER IT STILL ASKS FOR IS A RATE PER KILOMETRE (README §146),
 * and this step is now the ONLY place anybody is made to choose it — the server
 * stopped seeding the column, so a wizard that let the field through blank
 * would create a restaurant delivering free of charge with nobody having said
 * so. `draft.ts:validate` is what refuses.
 */

export default function MoneyStep({
  draft,
  set,
}: {
  draft: Draft;
  set: <K extends keyof Draft>(key: K, value: Draft[K]) => void;
}) {
  return (
    <Fields>
      <BankFields bank={draft} set={set} />

      {/* Stated rather than asked — see the module docstring. It is worth
          saying out loud on the form, because "their own rider" is an
          operational commitment the kitchen has to actually staff, and a rep
          who never saw the question might never raise it. */}
      <div className="sm:col-span-2 rounded-lg border border-black/10 bg-neutral-50 p-4 text-sm dark:border-white/10 dark:bg-white/5">
        <p className="font-medium">This restaurant delivers with its own rider.</p>
        <p className="mt-2 text-neutral-600 dark:text-neutral-400">
          NOKVO Dine does not book couriers. The kitchen needs somebody on a
          bike for every order it accepts, and riders are added from the
          restaurant&apos;s <strong>Delivery</strong> page once onboarding is
          finished. No wallet, no aggregator, and nothing to fund.
        </p>
      </div>

      {/* ⚠️ ASKED, NOT DEFAULTED, AND THE STEP REFUSES TO CONTINUE WITHOUT IT.
          `self_delivery_per_km_paise` is nullable because NULL means "never
          configured" and 0 means "free delivery, deliberately" — a real choice
          that must not be re-asked forever. That distinction only holds if
          somebody answers once, here.

          ⚠️ AND THE HINT WORKS THE SUM. A rate is hard to price in the
          abstract; what the owner is really agreeing to is what a diner at the
          far edge of their radius pays, so the label and hint say per km and
          the radius from step 2 is what turns it into a bill. */}
      <Text
        numeric
        label="What they charge per km for their own rider"
        value={draft.self_delivery_rate}
        onChange={(value) => set("self_delivery_rate", value)}
        placeholder="₹8"
        hint={`Per kilometre from the kitchen to the diner — ₹8/km over 4 km is ₹32. 0 for free delivery. Capped at ₹${SELF_DELIVERY_PER_KM_CAP_RUPEES}/km — they aren't paying an aggregator, so this is bounded on purpose.`}
      />
    </Fields>
  );
}
