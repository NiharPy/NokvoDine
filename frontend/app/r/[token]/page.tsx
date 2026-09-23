"use client";

import { use, useCallback, useEffect, useRef, useState } from "react";

import { metresBetween } from "@/lib/track/mercator";
import {
  ApiError,
  deliverRun,
  getRun,
  sendPing,
  startRun,
  type Run,
} from "@/lib/api";

/**
 * The delivery rider's page. Public, opened from a WhatsApp link, used one-handed.
 *
 * ⚠️ NO SESSION, AND THERE NEVER WILL BE ONE. A restaurant's own rider has no
 * console account: they are handed a link and they are standing next to a bike.
 * The token in the URL is the whole credential — `backend/app/api/self_delivery.py`
 * argues the surface, and every call from here goes through `publicRequest`,
 * which sends no cookie.
 *
 * ⚠️ BUILT FOR A PHONE IN ONE HAND, IN SUNLIGHT, WITH ONE BAR. Which is why:
 * the primary action is a single full-width button rather than a row of
 * choices; every state change is confirmed by the button's own label rather
 * than by a toast that scrolls away; and a failed tap leaves the button
 * pressable instead of disabling it, because the rider's answer to a failure is
 * to tap it again.
 *
 * ⚠️ LOCATION IS A PERMISSION, NOT A REQUIREMENT. A rider who declines still
 * delivers the food — only the tracking is lost — so a refusal is a quiet line
 * of text, never a blocker and never an error. The server enforces the boundary
 * anyway: `runs.record_ping` writes nothing unless the trip is actually under
 * way, because "the browser stopped asking" is not a privacy guarantee.
 */

/** The longest a position may go unreported while the trip is live.
 *
 *  ⚠️ THIS IS A CEILING, NOT A CADENCE — `MOVED_M` below is what usually fires.
 *  It was thirty seconds, which put a hard floor under how live the diner's
 *  page could ever be: a rider doing 25 km/h covers two hundred metres between
 *  reports, so the marker on the diner's map was, at worst, two streets behind
 *  the bike no matter how fast anything else in the system ran. */
const PING_MS = 10_000;

/** Report immediately once the rider has actually moved this far, whatever the
 *  timer says.
 *
 *  ⚠️ DISTANCE RATHER THAN A SHORTER TIMER, AND THE DIFFERENCE IS THE BATTERY.
 *  A rider waiting at a light produces no movement and therefore no requests;
 *  a rider on a clear road produces one every few seconds, which is exactly
 *  when the diner's map has something new to show. A timer alone cannot tell
 *  those apart and has to be wrong in one direction or the other.
 *
 *  Forty metres is above the noise floor of a phone GPS in a city — below it,
 *  a parked bike would report a jitter of its own making all afternoon. */
const MOVED_M = 40;

function rupees(paise: number): string {
  return `₹${(paise / 100).toLocaleString("en-IN", {
    minimumFractionDigits: 0,
    maximumFractionDigits: 2,
  })}`;
}

type LocationState = "idle" | "watching" | "denied" | "unavailable";

export default function RiderPage({
  params,
}: {
  params: Promise<{ token: string }>;
}) {
  const { token } = use(params);

  const [run, setRun] = useState<Run | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [gone, setGone] = useState(false);
  const [busy, setBusy] = useState(false);
  const [location, setLocation] = useState<LocationState>("idle");

  const load = useCallback(async () => {
    try {
      setRun(await getRun(token));
      setError(null);
    } catch (err) {
      if (err instanceof ApiError && err.status === 404) {
        // Bad, expired and revoked are one answer on purpose — the server will
        // not say which, so neither does this.
        setGone(true);
        return;
      }
      setError(err instanceof ApiError ? err.message : "Could not load this delivery.");
    }
  }, [token]);

  useEffect(() => {
    void load();
  }, [load]);

  // ------------------------------------------------------------- position
  //
  // `watchPosition` rather than a `setInterval` around `getCurrentPosition`:
  // the handset already knows when it has moved, and polling it on a timer
  // wakes the GPS on a battery the rider needs for the rest of the shift. The
  // interval below throttles what is SENT, not what is measured.
  const lastSent = useRef(0);
  const lastPlace = useRef<{ lat: number; lng: number } | null>(null);
  const started = run?.status === "started";

  useEffect(() => {
    if (!started) return;
    if (typeof navigator === "undefined" || !navigator.geolocation) {
      setLocation("unavailable");
      return;
    }

    const watch = navigator.geolocation.watchPosition(
      (position) => {
        setLocation("watching");

        const now = Date.now();
        const here = {
          lat: position.coords.latitude,
          lng: position.coords.longitude,
        };

        // Send when they have MOVED, or when the ceiling is up — whichever
        // comes first. The first fix of a trip always goes, because a rider
        // standing still outside the kitchen is still a rider the diner is
        // waiting to see appear.
        const since = lastPlace.current;
        const travelled = since ? metresBetween(since, here) : Infinity;
        if (travelled < MOVED_M && now - lastSent.current < PING_MS) return;

        lastSent.current = now;
        lastPlace.current = here;
        void sendPing(token, {
          ...here,
          accuracy: position.coords.accuracy,
        }).catch(() => {
          // Deliberately silent. A dropped position is not the rider's problem
          // and there is nothing for them to do about it — the next fix will
          // carry the same information a few seconds later.
          //
          // ⚠️ AND THE BOOKKEEPING ABOVE IS NOT ROLLED BACK. Rewinding it on a
          // failure turns one dead patch of road into a burst of retries the
          // moment the signal returns, all carrying positions the rider has
          // already left.
        });
      },
      (err) => {
        setLocation(err.code === err.PERMISSION_DENIED ? "denied" : "unavailable");
      },
      // `maximumAge: 0` — never hand back a cached fix. It was 15s, which is
      // longer than the reporting ceiling now is, so the handset could satisfy
      // a watch with a position older than the interval meant to bound it.
      { enableHighAccuracy: true, maximumAge: 0, timeout: 20_000 },
    );

    return () => {
      navigator.geolocation.clearWatch(watch);
      // A trip that stops and starts again is a new journey, not a continuation
      // of the last one's distance bookkeeping.
      lastPlace.current = null;
    };
  }, [started, token]);

  async function advance() {
    if (!run) return;
    setBusy(true);
    setError(null);
    try {
      setRun(run.status === "offered" ? await startRun(token) : await deliverRun(token));
    } catch (err) {
      setError(
        err instanceof ApiError ? err.message : "That didn't go through. Try again.",
      );
      // Re-read rather than trust the local copy: a 409 means the order moved
      // underneath this page, and the rider needs to see what it moved to.
      void load();
    } finally {
      setBusy(false);
    }
  }

  if (gone) {
    return (
      <Shell>
        <h1 className="text-xl font-semibold">This link no longer works</h1>
        <p className="mt-3 text-neutral-600 dark:text-neutral-400">
          It may have expired, or the order may have been cancelled. Ask the
          restaurant to send you a new one.
        </p>
      </Shell>
    );
  }

  if (!run) {
    return (
      <Shell>
        <p className="text-neutral-500">Loading the delivery…</p>
        {error && (
          <p role="alert" className="mt-3 text-red-700 dark:text-red-300">
            {error}
          </p>
        )}
      </Shell>
    );
  }

  const done = run.status === "delivered";
  const cancelled = run.status === "cancelled";

  return (
    <Shell>
      <p className="text-sm uppercase tracking-wide text-neutral-500">
        {run.restaurant_name}
      </p>
      <h1 className="mt-1 text-2xl font-semibold tabular-nums">{run.code}</h1>

      <ul className="mt-6 space-y-2 border-y border-black/10 py-4 dark:border-white/10">
        {run.items.map((item, index) => (
          <li key={index} className="flex gap-3 text-base">
            <span className="w-8 shrink-0 tabular-nums text-neutral-500">
              {item.qty}×
            </span>
            <span className="min-w-0">
              {item.name}
              {item.options.length > 0 && (
                <span className="block text-sm text-neutral-500">
                  {item.options.join(", ")}
                </span>
              )}
            </span>
          </li>
        ))}
      </ul>

      <dl className="mt-4 space-y-1 text-base">
        <div className="flex justify-between">
          <dt className="text-neutral-500">Delivery</dt>
          <dd className="tabular-nums">
            {run.delivery_paise === 0 ? "Free" : rupees(run.delivery_paise)}
          </dd>
        </div>
        <div className="flex justify-between text-lg font-semibold">
          <dt>Total to collect</dt>
          <dd className="tabular-nums">{rupees(run.total_paise)}</dd>
        </div>
      </dl>

      <section className="mt-6">
        <h2 className="text-sm uppercase tracking-wide text-neutral-500">
          Deliver to
        </h2>
        <p className="mt-1 text-base">{run.diner_name ?? "the customer"}</p>
        {run.address && (
          <p className="mt-1 text-base text-neutral-600 dark:text-neutral-400">
            {run.address}
          </p>
        )}

        <div className="mt-4 flex flex-wrap gap-2">
          {run.directions_url && (
            <a
              href={run.directions_url}
              target="_blank"
              rel="noopener noreferrer"
              className="rounded-xl border border-black/15 px-4 py-3 text-base font-medium transition hover:bg-black/5 dark:border-white/15 dark:hover:bg-white/5"
            >
              Directions
            </a>
          )}
          <a
            href={`tel:+${run.diner_phone}`}
            className="rounded-xl border border-black/15 px-4 py-3 text-base font-medium transition hover:bg-black/5 dark:border-white/15 dark:hover:bg-white/5"
          >
            Call customer
          </a>
        </div>
      </section>

      {/* The one action. Full width and bottom-most, because it is what the
          rider came here to press and the phone is in one hand. */}
      {!done && !cancelled && (
        <button
          onClick={advance}
          disabled={busy}
          className="mt-8 w-full rounded-2xl bg-emerald-600 px-6 py-5 text-lg font-semibold text-white transition hover:bg-emerald-700 disabled:opacity-60"
        >
          {busy
            ? "One moment…"
            : run.status === "offered"
              ? "Start delivery"
              : "Mark delivered"}
        </button>
      )}

      {done && (
        <p className="mt-8 rounded-2xl border border-emerald-500/40 bg-emerald-500/10 px-6 py-5 text-center text-lg font-semibold text-emerald-700 dark:text-emerald-300">
          Delivered. Thank you.
        </p>
      )}

      {cancelled && (
        <p className="mt-8 rounded-2xl border border-neutral-500/40 bg-neutral-500/10 px-6 py-5 text-center text-base">
          This order was cancelled. Check with the kitchen.
        </p>
      )}

      {error && (
        <p role="alert" className="mt-4 text-red-700 dark:text-red-300">
          {error}
        </p>
      )}

      {started && (
        <p className="mt-4 text-center text-sm text-neutral-500">
          {location === "watching"
            ? "The kitchen can see where you are."
            : location === "denied"
              ? "Location is off, so nobody can see where you are. The delivery still works."
              : location === "unavailable"
                ? "This phone can't share a location. The delivery still works."
                : "Asking for your location…"}
        </p>
      )}
    </Shell>
  );
}

/** Narrow, generously spaced, and centred: a phone held in one hand. */
function Shell({ children }: { children: React.ReactNode }) {
  return (
    <main className="mx-auto w-full max-w-md px-5 py-8">{children}</main>
  );
}
