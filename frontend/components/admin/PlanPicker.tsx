"use client";

import {
  MIN_MONTHLY_PAISE,
  MONTHLY_PAISE,
  PLANS,
  monthlyWithinBounds,
  type Plan,
} from "@/lib/api";
import { parseRupeesToPaise } from "@/lib/money";

const rupees = (paise: number) =>
  `₹${(paise / 100).toLocaleString("en-IN")}`;

/**
 * Choosing the plan, during onboarding, with the owner watching.
 *
 * ⚠️ THE MONTHLY PRICE IS THE SAME ON EVERY CARD AND IS SHOWN THAT WAY. What
 * differs between plans is the term committed to and what that unlocks — never
 * the monthly price. Presenting longer terms as cheaper per month would be a
 * discount nobody is offering, and the owner would find out on the first
 * invoice.
 *
 * ⚠️ **THE PRICE ITSELF IS NOW NEGOTIATED, AND THE FIELD SITS ABOVE THE CARDS
 * RATHER THAN ON THEM.** A rep agrees anything from ₹2,500 to ₹7,500 with the
 * owner present. One input above five cards says the thing that is true — the
 * price is a property of this deal, not of the plan — where a price box on each
 * card would invite five different answers to one question.
 *
 * ⚠️ AND EVERY CARD RE-PRICES AS IT IS TYPED. The committed total is the whole
 * reason the cards carry a second number, and a 12-month card still reading
 * ₹90,000 under a ₹2,500 deal is the discrepancy an owner finds on the screen
 * they are about to authorise a mandate on.
 *
 * ⚠️ AND THE CONTRACT VALUE IS LABELLED AS A COMMITMENT, NOT A BILL. The number
 * on the 12-month card is what they are agreeing to pay over a year, not what
 * is about to be charged — the charge is one month, twelve times. A number that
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
  monthlyPaise,
  onMonthlyChange,
  trial,
  onTrialChange,
}: {
  value: string | null;
  onChange: (code: string) => void;
  /** The agreed monthly price in paise, or null while the box is empty or
   *  unreadable — which is a state the step refuses to advance from. */
  monthlyPaise: number | null;
  onMonthlyChange: (paise: number | null, typed: string) => void;
  trial: boolean;
  onTrialChange: (on: boolean) => void;
}) {
  // ⚠️ **NULL UNTIL THE PRICE IS BOTH ENTERED AND LEGAL, AND THE CARDS SHOW A
  // DASH UNTIL THEN.** This was `monthlyPaise ?? MONTHLY_PAISE`, which put
  // ₹7,500 on every card before anybody had typed anything — the pre-filled
  // ceiling the input itself is careful to avoid, reintroduced one element
  // away. Worse, an out-of-range 9000 re-priced the cards to "₹54,000
  // committed over 6 months": a commitment the API will refuse, shown to a rep
  // and an owner as though it were the deal.
  const monthly =
    monthlyPaise !== null && monthlyWithinBounds(monthlyPaise)
      ? monthlyPaise
      : null;
  return (
    <div className="space-y-4">
      <div>
        <h2 className="text-sm font-semibold">Agree the monthly price</h2>
        <p className="mt-1 text-sm text-neutral-600 dark:text-neutral-400">
          Between {rupees(MIN_MONTHLY_PAISE)} and {rupees(MONTHLY_PAISE)} a
          month. The first month is charged when the owner sets up payment, and
          each later month on the same day.
        </p>
        <PriceField
          paise={monthlyPaise}
          onChange={onMonthlyChange}
        />
      </div>

      <div>
        <h2 className="text-sm font-semibold">Choose a term</h2>
        <p className="mt-1 text-sm text-neutral-600 dark:text-neutral-400">
          A longer term unlocks more; it does not change the monthly price.
        </p>
      </div>

      <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
        {PLANS.map((plan) => (
          <Card
            key={plan.code}
            plan={plan}
            monthlyPaise={monthly}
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
          {/* ⚠️ THIS SENTENCE IS READ OUT TO AN OWNER, AND §214 MADE THE OLD
              ONE FALSE. It promised "the 6-month plan's features — marketing
              and reminders", which is what a trial granted until the trial
              plan was narrowed to `basic_1`. A rep quoting the old copy would
              be selling a week of marketing that the server now refuses, and
              the owner finds out by clicking a campaign button that says no.
              The upgrade is named instead, because "what you get when you pay"
              is the thing the trial is meant to sell. */}
          <span className="mt-1 block text-neutral-600 dark:text-neutral-400">
            The restaurant opens today on the 1-month plan&rsquo;s features —
            Nokvo Dine access, taking orders over WhatsApp — and nothing is
            charged. Marketing, reminders and analytics come with the plan above
            once it is paid for. After seven days new orders stop.{" "}
            <strong>One trial per restaurant, ever.</strong>
          </span>
        </span>
      </label>
    </div>
  );
}

function Card({
  plan,
  monthlyPaise,
  selected,
  onSelect,
}: {
  plan: Plan;
  /** Null until a legal price is agreed — the card then quotes nothing rather
   *  than a figure nobody chose. */
  monthlyPaise: number | null;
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
        {monthlyPaise === null ? "—" : rupees(monthlyPaise)}
        <span className="text-xs font-normal text-neutral-500"> / month</span>
      </p>
      <p className="text-xs text-neutral-500">
        {monthlyPaise === null
          ? `over ${plan.months} ${plan.months === 1 ? "month" : "months"}`
          : `${rupees(monthlyPaise * plan.months)} committed over ${plan.months} ${
              plan.months === 1 ? "month" : "months"
            }`}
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

/**
 * The agreed monthly price, typed in rupees.
 *
 * ⚠️ **PARSED WITH `parseRupeesToPaise`, WHICH IS THE ONLY PLACE RUPEES BECOME
 * PAISE IN THIS CODEBASE.** `lib/money.ts` rounds rather than truncates, so
 * "2500.999" is ₹2,501 and not ₹2,500.99 — and re-implementing the conversion
 * here with a `* 100` would introduce a second, differently-wrong answer on the
 * one screen where the number is registered against a bank mandate.
 *
 * ⚠️ AND IT REPORTS `null` FOR EMPTY OR UNREADABLE, RATHER THAN FALLING BACK
 * TO A NUMBER. A price box that silently reads as ₹7,500 when somebody cleared
 * it is how a restaurant gets signed up for a figure nobody agreed to — the
 * error this codebase prefers is charging nothing until a person chooses.
 */
function PriceField({
  paise,
  onChange,
}: {
  paise: number | null;
  onChange: (paise: number | null, typed: string) => void;
}) {
  const bad = paise !== null && !monthlyWithinBounds(paise);

  return (
    <div className="mt-3">
      <label
        htmlFor="monthly-price"
        className="block text-xs font-medium text-neutral-600 dark:text-neutral-400"
      >
        Monthly price agreed with the owner
      </label>
      <div className="mt-1.5 flex items-center gap-2">
        <div className="relative">
          <span
            aria-hidden
            className="pointer-events-none absolute left-3 top-1/2 -translate-y-1/2 text-sm text-neutral-500"
          >
            ₹
          </span>
          <input
            id="monthly-price"
            inputMode="decimal"
            defaultValue={paise === null ? "" : String(paise / 100)}
            onChange={(event) => {
              const typed = event.target.value;
              onChange(typed.trim() ? parseRupeesToPaise(typed) : null, typed);
            }}
            aria-invalid={bad}
            className={`w-40 rounded-lg border bg-transparent py-2 pl-7 pr-3 text-sm tabular-nums transition ${
              bad
                ? "border-red-500/60"
                : "border-black/15 focus:border-black/40 dark:border-white/15 dark:focus:border-white/40"
            }`}
          />
        </div>
        <span className="text-xs text-neutral-500">per month</span>
      </div>

      {/* ⚠️ THE MESSAGE NAMES BOTH ENDS. "Invalid amount" sends a rep hunting;
          the two numbers are the whole rule and they fit on one line. */}
      {bad && (
        <p role="alert" className="mt-1.5 text-xs text-red-700 dark:text-red-300">
          Between {rupees(MIN_MONTHLY_PAISE)} and {rupees(MONTHLY_PAISE)}.
        </p>
      )}
      {paise === null && (
        <p className="mt-1.5 text-xs text-neutral-500">
          Nothing is charged until the owner sets up payment on their own phone.
        </p>
      )}
    </div>
  );
}
