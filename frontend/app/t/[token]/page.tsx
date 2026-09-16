"use client";

import { use, useCallback, useEffect, useState } from "react";

import {
  ApiError,
  getTracking,
  leaveFeedback,
  trackingMapUrl,
  type Tracking,
} from "@/lib/api";

/**
 * The diner's tracking page, opened from the "Track your rider" button in their
 * WhatsApp Flow.
 *
 * ⚠️ WHY THIS IS A WEB PAGE AND NOT ANOTHER FLOW SCREEN. A WhatsApp Flow has no
 * map component, and every Flow in this codebase is static — baked at send time,
 * nothing fetched while it is open (`backend/app/chat/flow.py`). "Where is my
 * rider" is a live question with a visual answer, so it is answered where a map
 * can actually be drawn. The Flow keeps the parts it is good at: the order
 * summary, and the feedback form.
 *
 * ⚠️ THE RIDER'S POSITION IS NOT ALWAYS HERE, AND THAT IS THE SERVER'S RULE.
 * `rider_lat` is null before the trip starts and null again the moment it ends —
 * a named worker's location is shown to a customer for the length of the
 * delivery they agreed to and not a moment after. This page renders the absence;
 * it never fills it in from a stale value it happens to still be holding.
 */

/** How often the page re-reads. Fast enough to feel live, slow enough that a
 *  phone left open on a table is not a load problem. */
const POLL_MS = 15_000;

function rupees(paise: number): string {
  return `₹${(paise / 100).toLocaleString("en-IN", {
    minimumFractionDigits: 0,
    maximumFractionDigits: 2,
  })}`;
}

export default function TrackingPage({
  params,
}: {
  params: Promise<{ token: string }>;
}) {
  const { token } = use(params);

  const [order, setOrder] = useState<Tracking | null>(null);
  const [gone, setGone] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [mapKey, setMapKey] = useState(0);
  const [mapBroken, setMapBroken] = useState(false);

  const load = useCallback(async () => {
    try {
      setOrder(await getTracking(token));
      setError(null);
    } catch (err) {
      if (err instanceof ApiError && err.status === 404) {
        setGone(true);
        return;
      }
      setError(err instanceof ApiError ? err.message : "Could not load this order.");
    }
  }, [token]);

  useEffect(() => {
    void load();
  }, [load]);

  // Stop polling once there is nothing left to change. A completed or cancelled
  // order is a receipt, and a page that keeps asking about one is spending
  // somebody's battery to be told the same thing.
  const settled =
    order !== null && (order.status === "completed" || order.status === "cancelled");

  useEffect(() => {
    if (settled || gone) return;
    const timer = setInterval(() => {
      void load();
      setMapKey((n) => n + 1);
    }, POLL_MS);
    return () => clearInterval(timer);
  }, [settled, gone, load]);

  if (gone) {
    return (
      <Shell>
        <h1 className="text-xl font-semibold">We can&rsquo;t find that order</h1>
        <p className="mt-3 text-neutral-600 dark:text-neutral-400">
          Check the link, or message the restaurant on WhatsApp.
        </p>
      </Shell>
    );
  }

  if (!order) {
    return (
      <Shell>
        <p className="text-neutral-500">Loading your order…</p>
        {error && (
          <p role="alert" className="mt-3 text-red-700 dark:text-red-300">
            {error}
          </p>
        )}
      </Shell>
    );
  }

  const riderVisible = order.rider_lat !== null && order.rider_lng !== null;
  // ⚠️ A COURIER HAS NO COORDINATES, so the card above cannot speak for one:
  // `riderVisible` is false for every aggregator delivery, and this page showed
  // them no rider at all. The provider's own page is the live answer, and the
  // rider's name is what can be said without one.
  const courierVisible =
    !riderVisible &&
    (order.rider_name !== null || order.courier_tracking_url !== null);
  const mappable = riderVisible || order.address !== null;

  return (
    <Shell>
      <p className="text-sm uppercase tracking-wide text-neutral-500">
        {order.restaurant_name}
      </p>
      <h1 className="mt-1 text-2xl font-semibold">
        {order.status_label.charAt(0).toUpperCase() + order.status_label.slice(1)}
      </h1>
      <p className="mt-1 font-mono text-sm text-neutral-500">{order.code}</p>

      {riderVisible && (
        <p className="mt-4 rounded-xl border border-emerald-500/40 bg-emerald-500/10 px-4 py-3 text-base text-emerald-800 dark:text-emerald-300">
          {order.rider_name ?? "Your rider"} is on the way
          {order.rider_km_away !== null && (
            <>
              {" "}
              — about{" "}
              <span className="font-semibold tabular-nums">
                {order.rider_km_away} km
              </span>{" "}
              away
            </>
          )}
          .
        </p>
      )}

      {courierVisible && (
        <div className="mt-4 rounded-xl border border-emerald-500/40 bg-emerald-500/10 px-4 py-3 text-base text-emerald-800 dark:text-emerald-300">
          <p>
            {order.rider_name
              ? `${order.rider_name} is on the way.`
              : `${order.courier_label ?? "A courier"} is bringing your order.`}
          </p>
          {order.courier_tracking_url && (
            <a
              href={order.courier_tracking_url}
              target="_blank"
              rel="noreferrer noopener"
              className="mt-2 inline-block font-medium underline underline-offset-4"
            >
              Track live{order.courier_label ? ` with ${order.courier_label}` : ""}
            </a>
          )}
        </div>
      )}

      {mappable && !mapBroken && (
        // eslint-disable-next-line @next/next/no-img-element -- served by our
        // own API as a proxied PNG, not a known-dimension asset next/image can
        // optimise, and it is re-fetched on every poll by design.
        <img
          src={trackingMapUrl(token, mapKey)}
          alt={riderVisible ? "Where your rider is" : "Where your order is going"}
          onError={() => setMapBroken(true)}
          className="mt-5 w-full rounded-xl border border-black/10 dark:border-white/10"
        />
      )}

      <dl className="mt-6 space-y-1 border-t border-black/10 pt-4 text-base dark:border-white/10">
        {order.address && (
          <div className="flex justify-between gap-4">
            <dt className="shrink-0 text-neutral-500">Going to</dt>
            <dd className="text-right">{order.address}</dd>
          </div>
        )}
        <div className="flex justify-between">
          <dt className="text-neutral-500">Total</dt>
          <dd className="tabular-nums font-medium">{rupees(order.total_paise)}</dd>
        </div>
      </dl>

      {order.can_review && <Feedback token={token} order={order} onSaved={setOrder} />}

      {error && (
        <p role="alert" className="mt-4 text-red-700 dark:text-red-300">
          {error}
        </p>
      )}
    </Shell>
  );
}

/**
 * ⚠️ SUBMITTING AGAIN CORRECTS THE FIRST ANSWER — it is not a duplicate and not
 * an error. The Flow this page is opened from can be reopened for as long as the
 * message exists, so somebody changing their mind is ordinary rather than
 * exceptional, and the server updates the one row rather than refusing.
 */
function Feedback({
  token,
  order,
  onSaved,
}: {
  token: string;
  order: Tracking;
  onSaved: (next: Tracking) => void;
}) {
  const [rating, setRating] = useState(order.my_rating ?? 0);
  const [comment, setComment] = useState(order.my_comment ?? "");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const already = order.my_rating !== null;

  async function submit() {
    if (rating === 0) return;
    setBusy(true);
    setError(null);
    try {
      onSaved(
        await leaveFeedback(token, {
          rating,
          comment: comment.trim() || undefined,
        }),
      );
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Could not send that.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <section className="mt-8 rounded-xl border border-black/10 p-4 dark:border-white/10">
      <h2 className="text-base font-medium">
        {already ? "Thanks for the feedback" : "How was it?"}
      </h2>

      <div className="mt-3 flex gap-2">
        {[1, 2, 3, 4, 5].map((value) => (
          <button
            key={value}
            onClick={() => setRating(value)}
            aria-label={`${value} out of 5`}
            aria-pressed={rating === value}
            className={`h-12 w-12 rounded-xl border text-lg transition ${
              value <= rating
                ? "border-amber-500 bg-amber-500/15 text-amber-700 dark:text-amber-300"
                : "border-black/15 text-neutral-400 dark:border-white/15"
            }`}
          >
            ★
          </button>
        ))}
      </div>

      <textarea
        value={comment}
        onChange={(event) => setComment(event.target.value)}
        rows={3}
        maxLength={1000}
        placeholder="Anything you'd like the kitchen to know? (optional)"
        className="mt-3 w-full rounded-xl border border-black/15 bg-white px-3 py-2 text-base dark:border-white/15 dark:bg-neutral-900"
      />

      <button
        onClick={submit}
        disabled={rating === 0 || busy}
        className="mt-3 w-full rounded-xl bg-neutral-900 px-4 py-3 text-base font-medium text-white transition hover:bg-neutral-700 disabled:opacity-50 dark:bg-white dark:text-neutral-900"
      >
        {busy ? "Sending…" : already ? "Update" : "Send"}
      </button>

      {error && (
        <p role="alert" className="mt-2 text-sm text-red-700 dark:text-red-300">
          {error}
        </p>
      )}
    </section>
  );
}

function Shell({ children }: { children: React.ReactNode }) {
  return <main className="mx-auto w-full max-w-md px-5 py-8">{children}</main>;
}
