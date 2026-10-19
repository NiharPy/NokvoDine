"use client";

import { useEffect, useRef, useState } from "react";

import { openPayUCheckout } from "@/lib/payu";
import { openSubscriptionCheckout as openCashfreeSubscriptionCheckout } from "@/lib/cashfree";
import { formatPaise } from "@/lib/money";
import {
  ApiError,
  createRestaurant,
  isPayUCheckout,
  startCheckout,
  type CreateRestaurantInput,
  type CreatedRestaurant,
  type SubscriptionCheckout,
} from "@/lib/api";

/**
 * The step where the restaurant stops being a draft and the money moves.
 *
 * ⚠️ THIS IS THE FIRST STEP THAT WRITES ANYTHING SERVER-SIDE, AND THAT IS THE
 * WHOLE SHAPE OF §124. Every earlier screen is held in `sessionStorage` and
 * posted nowhere. Payment is a hard gate before Meta's popup, and a payment
 * needs something to be paid for — so entering this step creates the
 * restaurant, shut, with a plan it has not paid for yet.
 *
 * ⚠️ CREATED ONCE, THEN REUSED. A rep who goes back a step and returns must not
 * create a second restaurant, so the id is held here and the create call is
 * made exactly once. The checkout form behind it is idempotent at the server
 * too — `POST .../subscription/checkout` re-signs one transaction id rather
 * than minting a new one per render.
 *
 * ⚠️ AND THE FORM POSTS ON A CLICK, NEVER ON MOUNT. An auto-submit navigates
 * the rep off the wizard before they have read the amount, and a re-render
 * would submit twice. The button is the surface.
 *
 * ⚠️ THE HIDDEN INPUTS ARE RENDERED EXACTLY AS THE SERVER RETURNED THEM. PayU's
 * hash covers those values, so a helpful `autocomplete`, a reordered field or a
 * trimmed string invalidates it — and PayU's refusal does not say which field
 * was touched.
 */
export default function PayStep({
  input,
  trial,
  created,
  onCreated,
}: {
  input: CreateRestaurantInput;
  /** ⚠️ **READ FROM A PROP, NOT FROM `input.free_trial`, AND THEY ARE THE SAME
   *  FACT ON PURPOSE.** The render below branches on it before `created`
   *  exists, which is the window the old code got wrong — see the trial branch
   *  further down. Taking it as a prop keeps it available to the early
   *  returns. */
  trial: boolean;
  created: CreatedRestaurant | null;
  onCreated: (result: CreatedRestaurant) => void;
}) {
  const [checkout, setCheckout] = useState<SubscriptionCheckout | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const started = useRef(false);

  // One-shot: create the restaurant, then ask for the signed form. Guarded by a
  // ref rather than by `created`, because the parent's state update arrives a
  // render later and a second effect run would create a second restaurant.
  useEffect(() => {
    if (started.current) return;
    started.current = true;

    (async () => {
      setBusy(true);
      try {
        const record = created ?? (await createRestaurant(input));
        if (!created) onCreated(record);
        // ⚠️ A TRIAL TAKES NO MANDATE AND OPENS NO CHECKOUT. Asking Cashfree to
        // mint a session for a subscription nobody is paying for would either
        // fail or, worse, succeed — and a rep who sees a payment form on a
        // trial will hand the phone over and take money for a free week.
        if (!input.free_trial) {
          setCheckout(await startCheckout(record.restaurant.id));
        }
      } catch (err) {
        setProblem(
          err instanceof ApiError
            ? err.message
            : "Could not set up the payment for this restaurant.",
        );
      } finally {
        setBusy(false);
      }
    })();
    // eslint-disable-next-line react-hooks/exhaustive-deps -- one-shot; see above
  }, []);

  if (problem) {
    return (
      <div className="rounded-lg border border-red-500/40 bg-red-50 px-4 py-3 text-sm text-red-900 dark:bg-red-950/30 dark:text-red-200">
        <p className="font-medium">{problem}</p>
        <p className="mt-2 text-red-800/80 dark:text-red-200/70">
          Nothing has been charged. Go back and try again, or check with
          engineering if this keeps happening.
        </p>
      </div>
    );
  }

  // ⚠️ **THE TRIAL BRANCH COMES BEFORE THE `!checkout` GUARD, AND THAT ORDER IS
  // THE BUG THIS FIXES (§215).** A trial deliberately never calls
  // `startCheckout`, so `checkout` stays null forever — and the guard below
  // reads a null `checkout` as "still loading". Every trial onboarding sat on
  // "Setting up the payment…" permanently, while the button beside it said
  // "Skip for now" and worked. The screen described work it had decided not to
  // do.
  if (trial) {
    if (busy || !created) {
      return (
        <p className="text-sm text-neutral-500">Creating the restaurant…</p>
      );
    }
    return (
      <div className="max-w-xl">
        {created.settlement_warning && (
          <p role="status" className="mb-4 text-sm text-amber-700 dark:text-amber-300">
            {created.settlement_warning} Retry registration from this
            restaurant’s Food payment settlements card after onboarding.
          </p>
        )}
        <div className="rounded-lg border border-sky-500/40 bg-sky-500/5 px-4 py-3">
          <p className="text-sm font-medium">
            {created.restaurant.name} is created, on a free trial until 1 January 2027.
          </p>
          <p className="mt-2 text-sm text-neutral-600 dark:text-neutral-400">
            Nothing has been charged and no plan has been agreed — that happens
            when the trial converts, from this restaurant’s own page in the
            console. The kitchen opens as soon as the owner accepts the terms
            and WhatsApp is connected.
          </p>
        </div>
        <p className="mt-4 text-sm text-neutral-600 dark:text-neutral-400">
          After 1 January 2027 new orders stop until a plan is agreed and the first
          month is paid.
        </p>
      </div>
    );
  }

  if (busy || !checkout || !created) {
    return (
      <p className="text-sm text-neutral-500">Setting up the payment…</p>
    );
  }

  const amount = formatPaise(created.monthly_paise);

  return (
    <div className="max-w-xl">
      {created.settlement_warning && <p role="status" className="mb-4 text-sm text-amber-700 dark:text-amber-300">
        {created.settlement_warning} Retry registration from this restaurant’s
        Food payment settlements card after onboarding.
      </p>}
      <div className="rounded-lg border border-black/10 bg-black/[0.03] px-4 py-3 dark:border-white/10 dark:bg-white/5">
        <p className="text-sm text-neutral-600 dark:text-neutral-400">
          First month, collected now
        </p>
        <p className="mt-1 text-2xl font-semibold tabular-nums">{amount}</p>
        <p className="mt-2 text-sm text-neutral-600 dark:text-neutral-400">
          Then {amount} a month for {created.term_months}{" "}
          {created.term_months === 1 ? "month" : "months"}, charged on this day
          of each month. Setting up the payment authorises those charges.
        </p>
      </div>

      <p className="mt-4 text-sm text-neutral-600 dark:text-neutral-400">
        {/* The rep is told plainly whose instrument this is, because nothing in
            the software can enforce it. */}
        The owner should enter their own card or UPI ID — the mandate is drawn
        on whichever account pays now, every month for the term.
      </p>

      <button
        type="button"
        onClick={() => {
          // ⚠️ ON A CLICK, NEVER ON MOUNT. An auto-open navigates the rep off
          // the wizard before they have read the amount, and a re-render would
          // do it twice.
          void (async () => {
            try {
              if (isPayUCheckout(checkout)) {
                openPayUCheckout(checkout);
              } else {
                await openCashfreeSubscriptionCheckout(
                  checkout.session_id,
                  checkout.mode,
                );
              }
            } catch (err) {
              // ⚠️ THE REAL ERROR GOES TO THE CONSOLE. A bare `catch {}` is what
              // hid the null-`fields` TypeError through three release attempts:
              // the rep read “try again in a moment” and engineering had nothing
              // to read at all. The rep still gets the calm sentence.
              console.error("subscription checkout failed to open", err);
              setProblem(
                "Could not open the payment page. Nothing has been charged — try again in a moment.",
              );
            }
          })();
        }}
        className="mt-5 rounded-lg bg-neutral-900 px-4 py-2.5 text-sm font-medium text-white hover:bg-neutral-700 dark:bg-white dark:text-neutral-900 dark:hover:bg-neutral-200"
      >
        Pay {amount} and continue
      </button>

      <p className="mt-3 text-xs text-neutral-500">
        This leaves the console and opens the payment gateway. You will be
        brought back here once the payment is done.
      </p>
    </div>
  );
}
