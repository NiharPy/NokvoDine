"use client";

import { useEffect, useState } from "react";

import { openCheckout } from "@/lib/cashfree";
import { formatPaise } from "@/lib/money";
import {
  ApiError,
  cancelMyPlan,
  getMyPlan,
  reactivateMyPlan,
  type SubscriptionView,
} from "@/lib/api";

/**
 * The owner's own plan, and the button that ends it. README §182.
 *
 * ⚠️ THIS IS THE FIRST TIME AN OWNER HAS BEEN ABLE TO SEE WHAT THEY PAY. Every
 * billing screen before this was staff-only, so "what plan am I on, what does
 * it cost, when does it renew" was a support question. A Cancel button with no
 * plan above it would be a destructive control attached to facts the person
 * pressing it cannot check.
 *
 * ⚠️ THE TYPED NAME IS NOT A SECOND "ARE YOU SURE". It mirrors
 * `components/admin/DeleteRestaurantButton.tsx`, whose docstring gives the
 * reason: a confirm button that supplies its own confirmation defeats the
 * guard. Naming the restaurant is an independent statement of *which* one, by
 * somebody who has read the dates beside it.
 *
 * ⚠️ AND THE DIALOG STATES ALL FOUR FACTS BEFORE THE FIELD IS EVEN ENABLED:
 * what is owed now, when service stops, when the data is deleted, and what
 * survives. §182 exists because a restaurant leaving is the one flow where
 * being surprised afterwards cannot be put right.
 */

const TONE: Record<SubscriptionView["status"], string> = {
  pending_mandate: "border-amber-500/40 bg-amber-500/5",
  trialing: "border-sky-500/40 bg-sky-500/5",
  active: "border-emerald-500/40 bg-emerald-500/5",
  past_due: "border-amber-500/40 bg-amber-500/5",
  cancelled: "border-neutral-500/40 bg-neutral-500/5",
  halted: "border-red-500/40 bg-red-500/5",
};

const LABEL: Record<SubscriptionView["status"], string> = {
  pending_mandate: "Payment not set up",
  trialing: "Free trial",
  active: "Active",
  past_due: "Payment failed",
  cancelled: "Ended",
  halted: "Halted",
};

/** A date the owner reads, not an ISO string. */
function on(value: string | null): string {
  if (!value) return "—";
  return new Date(value).toLocaleDateString("en-IN", {
    day: "numeric",
    month: "long",
    year: "numeric",
  });
}

/** 30 days after service stops — when the data goes. */
function purgeOn(effective: string | null): string {
  if (!effective) return "—";
  const when = new Date(effective);
  when.setDate(when.getDate() + 30);
  return on(when.toISOString());
}

const errorMessage = (err: unknown, fallback: string) =>
  err instanceof ApiError ? err.message : fallback;

export default function PlanCard() {
  const [plan, setPlan] = useState<SubscriptionView | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [open, setOpen] = useState(false);
  const [typed, setTyped] = useState("");
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    let active = true;
    getMyPlan()
      .then((row) => {
        if (active) setPlan(row);
      })
      .catch((err) => {
        if (!active) return;
        // 409 is "this account has no restaurant yet" and 404 is "no plan yet".
        // Neither is an error worth a red banner on a settings page.
        if (err instanceof ApiError && (err.status === 409 || err.status === 404)) {
          return;
        }
        setError(errorMessage(err, "Could not load your plan."));
      });
    return () => {
      active = false;
    };
  }, []);

  if (!plan) {
    return error ? (
      <p
        role="alert"
        className="rounded-lg border border-red-500/30 bg-red-500/10 px-3 py-2 text-sm text-red-700 dark:text-red-300"
      >
        {error}
      </p>
    ) : null;
  }

  const leaving = Boolean(plan.cancel_requested_at);
  const matches = typed.trim() === plan.restaurant_name.trim();

  async function cancel() {
    setBusy(true);
    setError(null);
    try {
      const started = await cancelMyPlan(reason.trim() || undefined);
      if (started.done) {
        // Nothing was owed, so there is no gateway to visit.
        setPlan(started.subscription);
        setOpen(false);
        return;
      }
      // ⚠️ OPENS ON A CLICK, NEVER ON MOUNT — `components/marketing/Composer.tsx`
      // states the rule. The owner leaves the page for Cashfree and comes back;
      // the webhook is what records the cancellation, not this return.
      await openCheckout(started.session_id ?? "", started.mode ?? "sandbox");
    } catch (err) {
      setError(errorMessage(err, "Could not start the cancellation."));
    } finally {
      setBusy(false);
    }
  }

  async function undo() {
    setBusy(true);
    setError(null);
    try {
      setPlan(await reactivateMyPlan());
    } catch (err) {
      setError(errorMessage(err, "Could not restore your plan."));
    } finally {
      setBusy(false);
    }
  }

  return (
    <section
      className={`rounded-xl border p-5 ${
        leaving ? "border-amber-500/40 bg-amber-500/5" : TONE[plan.status]
      }`}
    >
      <div className="flex flex-wrap items-baseline justify-between gap-2">
        <h2 className="text-sm font-semibold uppercase tracking-wide text-neutral-500">
          Your plan
        </h2>
        <span className="text-xs text-neutral-500">{LABEL[plan.status]}</span>
      </div>

      <p className="mt-2 text-lg font-semibold">{plan.plan_label}</p>
      <p className="text-sm text-neutral-600 dark:text-neutral-400">
        {formatPaise(plan.monthly_paise)} a month · {plan.term_months}-month term
      </p>

      <dl className="mt-4 grid grid-cols-2 gap-x-4 gap-y-2 text-sm">
        <dt className="text-neutral-500">Payments collected</dt>
        <dd>
          {plan.charges_collected} of {plan.term_months}
        </dd>
        <dt className="text-neutral-500">Next payment</dt>
        <dd>{leaving ? "—" : on(plan.next_debit_on)}</dd>
        <dt className="text-neutral-500">Term ends</dt>
        <dd>{on(plan.term_ends_at)}</dd>
        {plan.last_charge_at ? (
          <>
            <dt className="text-neutral-500">Last payment</dt>
            <dd>
              {plan.last_charge_paise ? formatPaise(plan.last_charge_paise) : "—"} on{" "}
              {on(plan.last_charge_at)}
            </dd>
          </>
        ) : null}
      </dl>

      {plan.blocking ? (
        <p className="mt-3 rounded-lg border border-amber-500/40 bg-amber-500/10 px-3 py-2 text-sm text-amber-900 dark:text-amber-200">
          {plan.blocking}
        </p>
      ) : null}

      {error ? (
        <p
          role="alert"
          className="mt-3 rounded-lg border border-red-500/30 bg-red-500/10 px-3 py-2 text-sm text-red-700 dark:text-red-300"
        >
          {error}
        </p>
      ) : null}

      {/* ---------------------------------------------------------- leaving */}

      {leaving ? (
        <div className="mt-4 border-t border-black/10 pt-4 dark:border-white/10">
          <p className="text-sm font-semibold text-amber-900 dark:text-amber-200">
            Your plan is set to end.
          </p>
          <p className="mt-1 text-sm text-neutral-700 dark:text-neutral-300">
            We stop taking orders on{" "}
            <span className="font-medium">{on(plan.cancel_effective_on)}</span>, and
            your data is deleted on{" "}
            <span className="font-medium">{purgeOn(plan.cancel_effective_on)}</span>.
            Until then nothing is lost and you can change your mind.
          </p>
          <button
            onClick={undo}
            disabled={busy}
            className="mt-3 rounded-lg bg-neutral-900 px-4 py-2 text-sm text-white transition hover:bg-neutral-700 disabled:cursor-not-allowed disabled:opacity-50 dark:bg-white dark:text-neutral-900 dark:hover:bg-neutral-200"
          >
            {busy ? "Restoring…" : "Keep my plan"}
          </button>
          <p className="mt-2 text-xs text-neutral-500">
            Restoring keeps everything, but your monthly payment was stopped at the
            bank — you will be asked to set it up again for the next term.
          </p>
        </div>
      ) : !open ? (
        <div className="mt-4 border-t border-black/10 pt-4 dark:border-white/10">
          <button
            onClick={() => setOpen(true)}
            className="rounded-lg border border-red-500/40 px-4 py-2 text-sm text-red-700 transition hover:bg-red-500/10 dark:text-red-300"
          >
            Cancel plan
          </button>
        </div>
      ) : (
        <div
          role="dialog"
          aria-label="Cancel plan"
          className="mt-4 rounded-xl border border-red-500/30 bg-red-500/5 p-4"
        >
          <p className="text-sm font-semibold text-red-800 dark:text-red-200">
            Cancel your plan?
          </p>

          <ul className="mt-2 space-y-1 text-sm text-neutral-700 dark:text-neutral-300">
            <li>
              You pay{" "}
              <span className="font-semibold">
                {formatPaise(plan.cancel_balance_paise)}
              </span>{" "}
              now — the rest of the term you committed to, as a single payment.
            </li>
            <li>
              We keep taking orders until{" "}
              <span className="font-medium">{on(plan.term_ends_at)}</span>, then stop
              and disconnect WhatsApp. Your number is released back to you.
            </li>
            <li>
              Your data is deleted on{" "}
              <span className="font-medium">{purgeOn(plan.term_ends_at)}</span> —
              menu, orders, riders, everything. Coming back means a new account.
            </li>
            <li className="text-neutral-500">
              Tax invoices and payout records are kept, because the law requires it.
              Ask us for an export before that date.
            </li>
          </ul>

          <label
            htmlFor="cancel-reason"
            className="mt-4 block text-xs uppercase tracking-wide text-neutral-500"
          >
            Anything we could have done better? (optional)
          </label>
          <input
            id="cancel-reason"
            value={reason}
            onChange={(event) => setReason(event.target.value)}
            maxLength={200}
            className="mt-1 w-full rounded-lg border border-black/15 bg-white px-3 py-2 text-sm dark:border-white/15 dark:bg-neutral-900"
          />

          <label
            htmlFor="confirm-name"
            className="mt-3 block text-xs uppercase tracking-wide text-neutral-500"
          >
            Type{" "}
            <span className="font-mono text-neutral-700 dark:text-neutral-300">
              {plan.restaurant_name}
            </span>{" "}
            to confirm
          </label>
          <input
            id="confirm-name"
            value={typed}
            onChange={(event) => setTyped(event.target.value)}
            autoComplete="off"
            autoFocus
            className="mt-1 w-full rounded-lg border border-black/15 bg-white px-3 py-2 font-mono text-sm dark:border-white/15 dark:bg-neutral-900"
          />

          <div className="mt-4 flex flex-wrap gap-2">
            <button
              onClick={cancel}
              disabled={!matches || busy}
              className="rounded-lg bg-red-600 px-4 py-2 text-sm text-white transition hover:bg-red-700 disabled:cursor-not-allowed disabled:opacity-50"
            >
              {busy
                ? "Working…"
                : plan.cancel_balance_paise > 0
                  ? `Pay ${formatPaise(plan.cancel_balance_paise)} and cancel`
                  : "Cancel my plan"}
            </button>
            <button
              onClick={() => {
                setOpen(false);
                setTyped("");
                setError(null);
              }}
              disabled={busy}
              className="rounded-lg border border-black/15 px-4 py-2 text-sm transition hover:bg-black/5 disabled:opacity-50 dark:border-white/15 dark:hover:bg-white/5"
            >
              Keep my plan
            </button>
          </div>
        </div>
      )}
    </section>
  );
}
