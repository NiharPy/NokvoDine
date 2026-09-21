"use client";

import { useEffect, useState } from "react";

import { openPayUCheckout } from "@/lib/payu";
import { openSubscriptionCheckout as openCashfreeSubscriptionCheckout } from "@/lib/cashfree";
import { formatPaise } from "@/lib/money";
import {
  ApiError,
  getSubscription,
  isPayUCheckout,
  startCheckout,
  type SubscriptionView,
} from "@/lib/api";

/**
 * What a restaurant is paying, and what is stopping it trading.
 *
 * ⚠️ THE FIRST CALLER THE BILLING ENDPOINTS HAVE EVER HAD. `GET .../subscription`
 * shipped months ago and nothing in the console called it; the mandate route
 * had no caller at all. A money surface with no UI is a money surface nobody
 * checks, which is how a restaurant ends up `past_due` for a month with
 * everybody assuming somebody else had noticed.
 *
 * ⚠️ IT SHOWS `blocking` RATHER THAN "not open yet". The two facts that hold a
 * kitchen shut have completely different remedies — one is a terms link to
 * resend to the owner, the other is a payment to take — and a rep who is told
 * only that something is wrong will guess.
 */

const TONE: Record<SubscriptionView["status"], string> = {
  active: "border-emerald-500/30 bg-emerald-500/5",
  // Serving, and on a clock. Blue rather than green: it is working, but it is
  // not settled, and a rep should read those differently at a glance.
  trialing: "border-sky-500/40 bg-sky-500/5",
  past_due: "border-amber-500/40 bg-amber-50 dark:bg-amber-950/25",
  pending_mandate: "border-amber-500/40 bg-amber-50 dark:bg-amber-950/25",
  cancelled: "border-black/10 bg-black/[0.03] dark:border-white/10 dark:bg-white/5",
  halted: "border-red-500/40 bg-red-50 dark:bg-red-950/25",
};

const LABEL: Record<SubscriptionView["status"], string> = {
  active: "Active",
  trialing: "Free trial",
  past_due: "Payment failed — still serving",
  pending_mandate: "Waiting for the first payment",
  cancelled: "Cancelled",
  halted: "Halted",
};

function trialLine(view: SubscriptionView): string | null {
  /* ⚠️ THE COUNTDOWN IS THE CONVERSION TOOL. No mandate is taken for a trial,
     so nothing converts on its own — a rep chasing "two days left" is the
     entire mechanism, and a date they have to subtract from today is not it. */
  if (view.status !== "trialing" || view.trial_days_left === null) return null;
  const days = view.trial_days_left;
  return `${days} day${days === 1 ? "" : "s"} left — then new orders stop until a plan is paid for.`;
}

function day(iso: string | null): string {
  if (!iso) return "—";
  return new Date(iso).toLocaleDateString(undefined, {
    day: "numeric",
    month: "short",
    year: "numeric",
  });
}

export default function SubscriptionCard({
  restaurantId,
}: {
  restaurantId: number;
}) {
  const [row, setRow] = useState<SubscriptionView | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [missing, setMissing] = useState(false);

  useEffect(() => {
    (async () => {
      try {
        setRow(await getSubscription(restaurantId));
      } catch (err) {
        // A restaurant predating subscriptions has none, and that is not an
        // error worth a red box on its page.
        if (err instanceof ApiError && err.status === 404) setMissing(true);
        else setProblem("Could not load the subscription.");
      }
    })();
  }, [restaurantId]);

  async function takePayment() {
    setBusy(true);
    setProblem(null);
    try {
      const checkout = await startCheckout(restaurantId);
      // ⚠️ NO HIDDEN FORM AND NO NEXT-TICK SUBMIT ANY MORE. PayU needed the
      // inputs rendered before they could be posted; Cashfree takes a session
      // id, so the click opens checkout directly.
      if (isPayUCheckout(checkout)) {
        openPayUCheckout(checkout);
      } else {
        await openCashfreeSubscriptionCheckout(
          checkout.session_id,
          checkout.mode,
        );
      }
    } catch (err) {
      // The gateway's own words are lost to the rep by design; keep them for
      // whoever has to explain why a payment page did not open.
      console.error("subscription checkout failed to open", err);
      setProblem(
        err instanceof ApiError ? err.message : "Could not start the payment.",
      );
      setBusy(false);
    }
  }

  if (missing) return null;
  if (!row) {
    return (
      <section className="rounded-xl border border-black/10 p-5 dark:border-white/10">
        <p className="text-sm text-neutral-500">
          {problem ?? "Loading subscription…"}
        </p>
      </section>
    );
  }

  const unpaid = row.charges_collected === 0;

  return (
    <section className={`rounded-xl border p-5 ${TONE[row.status]}`}>
      <div className="flex flex-wrap items-baseline justify-between gap-2">
        <h2 className="text-sm font-semibold uppercase tracking-wide">
          Subscription
        </h2>
        <span className="text-sm font-medium">{LABEL[row.status]}</span>
      </div>

      {trialLine(row) ? (
        /* ⚠️ THE TRIAL REPLACES THE PRICE LINE RATHER THAN SITTING BESIDE IT.
           "₹7,500 a month for 6 months" is what they will owe if they convert,
           not what is happening — printing both invites a rep to read the wrong
           one to an owner who has paid nothing. */
        <p className="mt-3 text-base">
          <strong>Free trial</strong> — {row.plan_label} features.{" "}
          {trialLine(row)}
        </p>
      ) : (
        <p className="mt-3 text-base">
          <strong>{row.plan_label}</strong> — {formatPaise(row.monthly_paise)} a
          month for {row.term_months}{" "}
          {row.term_months === 1 ? "month" : "months"}.
        </p>
      )}

      <dl className="mt-4 grid gap-x-6 gap-y-2 text-sm sm:grid-cols-2">
        <div className="flex justify-between sm:block">
          <dt className="text-neutral-600 dark:text-neutral-400">Collected</dt>
          <dd className="tabular-nums">
            {row.charges_collected} of {row.term_months}
          </dd>
        </div>
        <div className="flex justify-between sm:block">
          <dt className="text-neutral-600 dark:text-neutral-400">Last charge</dt>
          <dd className="tabular-nums">
            {row.last_charge_paise !== null
              ? `${formatPaise(row.last_charge_paise)} · ${day(row.last_charge_at)}`
              : "—"}
          </dd>
        </div>
        <div className="flex justify-between sm:block">
          <dt className="text-neutral-600 dark:text-neutral-400">Next charge</dt>
          <dd className="tabular-nums">{day(row.next_debit_on)}</dd>
        </div>
        <div className="flex justify-between sm:block">
          <dt className="text-neutral-600 dark:text-neutral-400">Term ends</dt>
          <dd className="tabular-nums">{day(row.term_ends_at)}</dd>
        </div>
      </dl>

      {row.blocking && (
        <p className="mt-4 rounded-lg bg-white/60 px-3 py-2 text-sm dark:bg-black/30">
          <strong>Not trading yet.</strong> {row.blocking}
        </p>
      )}

      {problem && (
        <p className="mt-3 text-sm text-red-700 dark:text-red-300">{problem}</p>
      )}

      {unpaid && row.status === "pending_mandate" && (
        <>
          <button
            type="button"
            onClick={takePayment}
            disabled={busy}
            className="mt-4 rounded-lg bg-neutral-900 px-4 py-2 text-sm font-medium text-white hover:bg-neutral-700 disabled:opacity-50 dark:bg-white dark:text-neutral-900 dark:hover:bg-neutral-200"
          >
            {busy ? "Opening PayU…" : "Take the first payment"}
          </button>
          <p className="mt-2 text-xs text-neutral-600 dark:text-neutral-400">
            The owner should enter their own card or UPI ID — the mandate is
            drawn on whichever account pays.
          </p>
        </>
      )}

      {row.status === "past_due" && (
        <p className="mt-4 text-sm">
          A charge failed. The kitchen is still serving — this is a warning, not
          a shutdown, and the next attempt is automatic.
        </p>
      )}
    </section>
  );
}
