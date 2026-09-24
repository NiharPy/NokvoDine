"use client";

import { use, useCallback, useEffect, useMemo, useRef, useState } from "react";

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

/**
 * The Android app, when this page is running inside it.
 *
 * ⚠️ THE SAME LINK OPENS BOTH, AND THAT IS THE POINT. A rider with the app
 * installed gets this page in a WebView with `NokvoRider` attached; a rider
 * without it gets the same page in a browser and the wake-locked fallback
 * below. Nothing here is conditional on which one they are — except who does
 * the reporting.
 */
type RiderBridge = {
  isNative: () => boolean;
  version: () => string;
  startTracking: (token: string, code: string | null) => void;
  stopTracking: () => void;
};

declare global {
  interface Window {
    NokvoRider?: RiderBridge;
  }
}

function bridge(): RiderBridge | null {
  if (typeof window === "undefined") return null;
  const found = window.NokvoRider;
  // A bridge that does not answer `isNative` is not ours.
  try {
    return found && found.isNative() ? found : null;
  } catch {
    return null;
  }
}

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

  // ⚠️ THE APP OWNS THE STREAM WHEN THERE IS ONE, AND THIS PAGE STANDS DOWN.
  // Both reporting at once would double every position and halve the battery
  // for nothing — and the service keeps going when this page is gone, which is
  // the entire reason it exists. The browser path below is what a rider without
  // the app still gets.
  const native = useMemo(() => bridge(), []);

  useEffect(() => {
    if (!native || !run) return;

    if (run.status === "started") {
      native.startTracking(token, run.code);
      setLocation("watching");
      return;
    }

    // Delivered, cancelled, or handed to somebody else: the trip is over and a
    // foreground service must not outlive it.
    if (run.status === "delivered" || run.status === "cancelled") {
      native.stopTracking();
    }
  }, [native, run, token]);

  useEffect(() => {
    if (!started) return;
    // Handled natively; nothing for the browser to do.
    if (native) return;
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
      // ⚠️ `maximumAge: 0` WAS A MISTAKE AND IS REVERTED. Demanding a fresh
      // fix every time means a handset that cannot get one — in a lift, under
      // a flyover, in a building — produces NOTHING rather than something
      // slightly old. A ten-second-old position is a street away at delivery
      // speed; no position at all is a marker frozen at the kitchen. The
      // diner's page already dims a stale fix and says how old it is, so the
      // honest trade is to send what the phone has.
      { enableHighAccuracy: true, maximumAge: 10_000, timeout: 30_000 },
    );

    return () => {
      navigator.geolocation.clearWatch(watch);
      // A trip that stops and starts again is a new journey, not a continuation
      // of the last one's distance bookkeeping.
      lastPlace.current = null;
    };
  }, [started, token, native]);

  // ------------------------------------------------------- keeping it alive
  //
  // ⚠️ THE BUG THIS EXISTS FOR, AND IT IS THE WHOLE REASON TRACKING "DID NOT
  // WORK". Every mobile browser suspends a backgrounded page: the screen locks,
  // the rider pockets the phone, and `watchPosition` stops delivering. Nothing
  // errors. The rider sees a page that says the kitchen can see them, the diner
  // sees a marker frozen where the trip began, and the server has a handful of
  // pings clustered around the moments somebody happened to look at the screen.
  // Production bore this out before it was fixed: one nine-minute trip reported
  // four positions.
  //
  // A screen wake lock is the only lever a web page has. It is not a cure — the
  // rider can still lock the phone deliberately, and iOS below 16.4 has no wake
  // lock at all — which is why `location` below now tells the truth instead of
  // claiming the kitchen can see them.
  const [awake, setAwake] = useState(false);

  useEffect(() => {
    if (!started) return;
    // Pointless inside the app: the service does not care whether the screen
    // is on, and holding a wake lock would burn the battery to no purpose.
    if (native) return;
    // `navigator.wakeLock` is absent on older iOS; the feature check is the
    // support matrix.
    const api = navigator.wakeLock;
    if (!api) return;

    let sentinel: WakeLockSentinel | null = null;
    let dropped = false;

    const hold = async () => {
      if (document.visibilityState !== "visible" || sentinel) return;
      try {
        const held = await api.request("screen");
        if (dropped) {
          void held.release().catch(() => {});
          return;
        }
        sentinel = held;
        setAwake(true);
        // ⚠️ RE-ACQUIRED, NOT ACQUIRED ONCE. The platform releases the lock
        // every time the page is hidden — a notification, a glance at Maps —
        // and it does not come back on its own.
        held.addEventListener("release", () => {
          sentinel = null;
          setAwake(false);
        });
      } catch {
        setAwake(false);
      }
    };

    void hold();
    const onVisible = () => {
      if (document.visibilityState === "visible") void hold();
    };
    document.addEventListener("visibilitychange", onVisible);

    return () => {
      dropped = true;
      document.removeEventListener("visibilitychange", onVisible);
      void sentinel?.release().catch(() => {});
      setAwake(false);
    };
  }, [started, native]);

  // ⚠️ AND A POSITION THE MOMENT THE PAGE COMES BACK. However long the phone
  // was asleep, the first thing the diner should get is where the rider is NOW
  // — not whenever the watch next happens to fire. This deliberately ignores
  // the distance gate: after a gap, "they have not moved 40 metres" is not a
  // reason to stay silent, because the diner has been looking at a stale dot.
  useEffect(() => {
    if (!started) return;
    if (native) return;
    if (typeof navigator === "undefined" || !navigator.geolocation) return;

    const catchUp = () => {
      if (document.visibilityState !== "visible") return;
      navigator.geolocation.getCurrentPosition(
        (position) => {
          const here = {
            lat: position.coords.latitude,
            lng: position.coords.longitude,
          };
          lastSent.current = Date.now();
          lastPlace.current = here;
          void sendPing(token, {
            ...here,
            accuracy: position.coords.accuracy,
          }).catch(() => {});
        },
        () => {},
        { enableHighAccuracy: true, maximumAge: 30_000, timeout: 15_000 },
      );
    };

    document.addEventListener("visibilitychange", catchUp);
    return () => document.removeEventListener("visibilitychange", catchUp);
  }, [started, token, native]);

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

      {/* ⚠️ THIS USED TO SAY "The kitchen can see where you are" AND STOP
          THERE, WHICH WAS THE MOST MISLEADING LINE ON THE PAGE. It was true for
          as long as the rider was looking at it and false from the second the
          screen locked — and the rider, having granted the permission and been
          thanked for it, had no way to know the sharing had stopped. The
          sentence a rider needs is not "thank you", it is "this only works
          while this screen is on". */}
      {started && (
        <div className="mt-6">
          {location === "watching" ? (
            <div className="rounded-2xl border border-emerald-500/40 bg-emerald-500/10 px-5 py-4">
              <p className="text-base font-semibold text-emerald-700 dark:text-emerald-300">
                Sharing your location
              </p>
              <p className="mt-1 text-sm text-emerald-800/80 dark:text-emerald-200/80">
                {native
                  ? "Keeps working with the screen off and the phone in your pocket. Stops when you mark the order delivered."
                  : awake
                    ? "This screen will stay on until you mark the order delivered. Leave the phone on the mount, or keep this page open."
                    : "Keep this page open — sharing stops when the phone locks or you switch apps, and the customer's map freezes where you were."}
              </p>
            </div>
          ) : (
            <p className="text-center text-sm text-neutral-500">
              {location === "denied"
                ? "Location is off, so nobody can see where you are. The delivery still works."
                : location === "unavailable"
                  ? "This phone can't share a location. The delivery still works."
                  : "Asking for your location…"}
            </p>
          )}
        </div>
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
