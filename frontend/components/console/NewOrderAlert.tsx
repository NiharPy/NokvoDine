"use client";

import Link from "next/link";
import { useCallback, useEffect, useRef, useState } from "react";

import * as alarm from "@/lib/console/alarm";
import { useLiveOrders } from "@/lib/console/useLiveOrders";

/**
 * What happens when an order arrives and nobody is looking at the screen.
 *
 * Three layers, because each one fails in a different place:
 *
 *   the sound    — carries across a kitchen, but only while the tab is open
 *   a banner     — survives the sound being muted, but needs eyes on the screen
 *   an OS notice — reaches a backgrounded tab, but not a closed browser
 *
 * ⚠️ NONE OF THEM REACH A PHONE WITH THE BROWSER SHUT. That needs Web Push, and
 * on iOS it needs the console installed to the home screen first. This is the
 * layer that works today, on the tablet a kitchen actually has on the counter.
 */
export function NewOrderAlert() {
  const { arrived, acknowledge } = useLiveOrders();
  const [needsSound, setNeedsSound] = useState(false);
  const notified = useRef<Set<number>>(new Set());

  // ------------------------------------------------------------- the sound
  useEffect(() => {
    if (!arrived.length) {
      alarm.stop();
      return;
    }
    if (!alarm.supported()) return;

    if (alarm.unlocked()) {
      alarm.start();
      return;
    }

    // ⚠️ A TABLET LEFT OPEN SINCE BREAKFAST HAS HAD NO GESTURE FOR HOURS, so
    // autoplay is blocked and `unlock()` will fail. Trying anyway is still
    // right — a page somebody clicked a minute ago succeeds silently — and the
    // button is what covers the rest.
    void alarm.unlock().then((ok) => {
      setNeedsSound(!ok);
      if (ok) alarm.start();
    });
  }, [arrived.length]);

  // Stop making noise if the component goes away with the alarm running.
  useEffect(() => () => alarm.stop(), []);

  // -------------------------------------------------------- the OS notice
  useEffect(() => {
    if (!arrived.length) return;
    if (typeof Notification === "undefined") return;
    if (Notification.permission !== "granted") return;

    for (const order of arrived) {
      if (notified.current.has(order.id)) continue;
      notified.current.add(order.id);
      try {
        // `tag` collapses repeats of the same order into one notice rather
        // than stacking a new one on every poll.
        new Notification("New order", {
          body: `${order.code} — tap to open the board`,
          tag: `order-${order.id}`,
        });
      } catch {
        // Some browsers refuse construction outside a service worker. The
        // banner and the sound are unaffected.
      }
    }
  }, [arrived]);

  const enableSound = useCallback(async () => {
    const ok = await alarm.unlock();
    setNeedsSound(!ok);
    if (ok && arrived.length) alarm.start();
    // Asked at the same moment, because both are "let this screen tell me
    // things" and a kitchen should be interrupted once, not twice.
    if (typeof Notification !== "undefined" && Notification.permission === "default") {
      try {
        await Notification.requestPermission();
      } catch {
        // Safari on older versions throws rather than returning a promise.
      }
    }
  }, [arrived.length]);

  const dismiss = useCallback(() => {
    alarm.stop();
    acknowledge();
  }, [acknowledge]);

  if (!arrived.length) return null;

  const first = arrived[0];
  const more = arrived.length - 1;

  return (
    <div
      role="alert"
      aria-live="assertive"
      className="sticky top-0 z-40 border-b border-emerald-600/40 bg-emerald-600 text-white"
    >
      <div className="mx-auto flex w-full max-w-6xl flex-wrap items-center gap-3 px-4 py-3">
        <span className="relative flex size-3 shrink-0">
          <span className="absolute inline-flex size-full animate-ping rounded-full bg-white/70" />
          <span className="relative inline-flex size-3 rounded-full bg-white" />
        </span>

        <p className="min-w-0 flex-1 text-base font-semibold">
          {arrived.length === 1 ? "New order" : `${arrived.length} new orders`}
          <span className="ml-2 font-mono text-sm font-normal opacity-90">
            {first.code}
            {more > 0 && ` +${more}`}
          </span>
        </p>

        {needsSound && (
          // ⚠️ SHOWN ONLY WHEN THE BROWSER ACTUALLY REFUSED. A permanent
          // "enable sound" button on a console that already makes noise is
          // noise of its own, and gets tuned out along with everything else.
          <button
            type="button"
            onClick={enableSound}
            className="rounded-lg bg-white/15 px-3 py-2 text-sm font-semibold ring-1 ring-white/30 transition hover:bg-white/25"
          >
            Turn on sound
          </button>
        )}

        <Link
          href="/orders"
          onClick={dismiss}
          className="rounded-lg bg-white px-3 py-2 text-sm font-semibold text-emerald-700 transition hover:bg-emerald-50"
        >
          Open orders
        </Link>

        <button
          type="button"
          onClick={dismiss}
          aria-label="Dismiss"
          className="rounded-lg px-3 py-2 text-sm font-semibold ring-1 ring-white/30 transition hover:bg-white/15"
        >
          Got it
        </button>
      </div>
    </div>
  );
}
