"use client";

import { MONTHLY_PAISE, PLANS, type Plan } from "@/lib/api";

const rupees = (paise: number) =>
  `₹${(paise / 100).toLocaleString("en-IN")}`;

/**
 * Choosing the plan, during onboarding, with the owner watching.
 *
 * ⚠️ THE MONTHLY PRICE IS THE SAME ON EVERY CARD AND IS SHOWN THAT WAY. All
 * five plans are ₹7,500/month; what differs is the term committed to and what
 * that unlocks. Presenting longer terms as cheaper per month would be a
 * discount nobody is offering, and the owner would find out on the first
 * invoice.
 *
 * ⚠️ AND THE CONTRACT VALUE IS LABELLED AS A COMMITMENT, NOT A BILL. ₹90,000 on
 * the 12-month card is what they are agreeing to pay over a year, not what is
 * about to be charged — the charge is ₹7,500, twelve times. A number that
 * large, unexplained, next to a payment step, is how somebody walks away from a
 * deal they had already agreed to.
 *
 * ⚠️ THE COPY NO LONGER SAYS "NOTHING IS CHARGED UPFRONT", AND MUST NOT SAY IT
 * AGAIN. It was true until §124 made payment a hard gate: the first month is
 * now collected two steps after this card, before the restaurant can trade.
 * `app/legal/terms/v2.md` was reissued for the same reason.
 */
export default function PlanPicker({
  value,
  onChange,
  trial,
  onTrialChange,
}: {
  value: string | null;
  onChange: (code: string) => void;
  trial: boolean;
  onTrialChange: (on: boolean) => void;
}) {
  return (
    <div className="space-y-4">
      <div>
        <h2 className="text-sm font-semibold">Choose a plan</h2>
        <p className="mt-1 text-sm text-neutral-600 dark:text-neutral-400">
          Every plan is {rupees(MONTHLY_PAISE)} a month. The first month is
          charged when the owner sets up payment, and each later month on the
          same day. A longer term unlocks more; it does not cost more per month.
        </p>
      </div>

      <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
        {PLANS.map((plan) => (
          <Card
            key={plan.code}
            plan={plan}
            selected={value === plan.code}
            onSelect={() => onChange(plan.code)}
          />
        ))}
      </div>

      {/* ⚠️ A MODIFIER ON THE SALE, NOT A SIXTH PLAN. It is deliberately not a
          card in the grid above: a trial has no term, no price and no
          commitment, and putting it beside five plans that have all three
          invites a rep to present it as the cheap option rather than as a way
          in. The plan chosen above still records what was actually sold. */}
      <label
        className={`flex cursor-pointer items-start gap-3 rounded-xl border p-4 transition ${
          trial
            ? "border-sky-500/50 bg-sky-500/5"
            : "border-black/10 hover:bg-black/[0.02] dark:border-white/10 dark:hover:bg-white/[0.03]"
        }`}
      >
        <input
          type="checkbox"
          checked={trial}
          onChange={(event) => onTrialChange(event.target.checked)}
          className="mt-1"
        />
        <span className="text-sm">
          <span className="font-medium">Start with a 7-day free trial</span>
          <span className="mt-1 block text-neutral-600 dark:text-neutral-400">
            The restaurant opens today with the 6-month plan&rsquo;s features —
            marketing and reminders — and nothing is charged. After seven days
            new orders stop until the plan above is paid for.{" "}
            <strong>One trial per restaurant, ever.</strong>
          </span>
        </span>
      </label>
    </div>
  );
}

function Card({
  plan,
  selected,
  onSelect,
}: {
  plan: Plan;
  selected: boolean;
  onSelect: () => void;
}) {
  return (
    <button
      type="button"
      onClick={onSelect}
      aria-pressed={selected}
      className={`rounded-xl border p-4 text-left transition ${
        selected
          ? "border-neutral-900 ring-2 ring-neutral-900/15 dark:border-white dark:ring-white/20"
          : "border-black/10 hover:border-black/25 dark:border-white/10 dark:hover:border-white/25"
      }`}
    >
      <div className="flex items-baseline justify-between gap-2">
        <span className="text-sm font-semibold">{plan.label}</span>
        {plan.priority && (
          <span className="rounded-full bg-amber-100 px-2 py-0.5 text-[10px] font-medium uppercase tracking-wide text-amber-900 dark:bg-amber-900/40 dark:text-amber-200">
            Priority
          </span>
        )}
      </div>

      <p className="mt-2 text-lg font-semibold tabular-nums">
        {rupees(MONTHLY_PAISE)}
        <span className="text-xs font-normal text-neutral-500"> / month</span>
      </p>
      <p className="text-xs text-neutral-500">
        {rupees(MONTHLY_PAISE * plan.months)} committed over {plan.months}{" "}
        {plan.months === 1 ? "month" : "months"}
      </p>

      <p className="mt-3 text-xs font-medium">{plan.unlock}</p>
      <ul className="mt-1.5 space-y-1 text-xs text-neutral-600 dark:text-neutral-400">
        {plan.perks.slice(0, 4).map((perk) => (
          <li key={perk}>· {perk}</li>
        ))}
        {plan.perks.length > 4 && (
          <li className="text-neutral-500">
            · and {plan.perks.length - 4} more
          </li>
        )}
      </ul>
    </button>
  );
}
