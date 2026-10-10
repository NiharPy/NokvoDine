"use client";

import { useCallback, useEffect, useState } from "react";

import {
  ApiError,
  connectWhatsApp,
  getRestaurantConnection,
  retryWhatsApp,
  type WhatsAppConnection,
} from "@/lib/api";
import { NO_CONNECTION, STATUS_LABEL, TONE_CLASS } from "@/lib/whatsapp";
import EmbeddedSignup from "./EmbeddedSignup";

/**
 * A restaurant's connection, as staff see it.
 *
 * TWO DIFFERENCES FROM THE MERCHANT'S VIEW, both deliberate.
 *
 * It shows `last_error` VERBATIM. Meta's refusals name the exact missing
 * permission or the step that failed, and staff are the audience — on the
 * merchant page a raw provider error is a support ticket, here it is the
 * answer.
 *
 * It offers Retry. A connection can stall between the grant being stored and
 * the subscription verifying; the token is already saved, so finishing it needs
 * no second popup and no second visit to the restaurant.
 *
 * ⚠️ **AND SINCE §216 IT OFFERS THE POPUP ITSELF, WHICH IS A DIFFERENT REMEDY
 * FOR A DIFFERENT FAILURE.** Retry finishes a connection that EXISTS. If the
 * popup was never completed — the rep closed the tab, Meta refused the grant,
 * the wizard 409'd on a gate — there is no row at all, and this card used to
 * show a status pill and nothing else. The restaurant was a dead end: created,
 * entitled to trade, and permanently unconnectable from the console. Onboarding
 * was the only surface that could run Embedded Signup, and onboarding is a
 * one-way wizard nobody can re-enter for an existing restaurant.
 *
 *     no row          → run the popup (a fresh code; `POST .../connect`)
 *     row, not live   → Retry (the stored token; `POST .../retry`)
 *     row, live       → nothing to do
 *
 * ⚠️ THE TWO ARE NEVER BOTH OFFERED. A second popup against a connected
 * restaurant would attach a second WABA, which `connect_whatsapp` refuses with
 * a 409 — so the card must not invite it either.
 */
export default function WhatsAppCard({
  restaurantId,
  restaurantName,
}: {
  restaurantId: number;
  /** For the popup's own copy — the rep is handing the laptop to this
   *  restaurant's owner, and a dialog naming nobody is a dialog that gets
   *  clicked through on the wrong account. */
  restaurantName: string;
}) {
  const [connection, setConnection] = useState<WhatsAppConnection | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  // ⚠️ **SEPARATE FROM `connection === null`, BECAUSE THAT MEANS TWO THINGS.**
  // It is both "not fetched yet" and "fetched, and there is no connection" —
  // and §216 hangs a popup off the second. Without this flag the signup button
  // flashes on every mount, inviting a rep to start a second WABA on a
  // restaurant that already has one, before the fetch has said so.
  const [loaded, setLoaded] = useState(false);

  const load = useCallback(() => {
    let active = true;
    getRestaurantConnection(restaurantId)
      .then((next) => {
        if (!active) return;
        setConnection(next);
        setLoaded(true);
      })
      .catch((err) => {
        if (!active) return;
        if (err instanceof ApiError && err.status === 409) {
          // 409 is this endpoint's "no connection", not a failure — and it is
          // exactly the state the popup below exists for.
          setConnection(null);
          setLoaded(true);
          return;
        }
        setError(
          err instanceof ApiError ? err.message : "Could not load the connection.",
        );
      });
    return () => {
      active = false;
    };
  }, [restaurantId]);

  useEffect(() => load(), [load]);

  async function retry() {
    setBusy(true);
    setError(null);
    try {
      setConnection(await retryWhatsApp(restaurantId));
    } catch (err) {
      setError(
        err instanceof ApiError ? err.message : "Could not finish the connection.",
      );
    } finally {
      setBusy(false);
    }
  }

  async function onCode(
    code: string,
    hints: { waba_id?: string; phone_number_id?: string },
  ) {
    setBusy(true);
    setError(null);
    try {
      const result = await connectWhatsApp(restaurantId, {
        code,
        // Hints only — the server derives the real WABA from the token and
        // refuses one these name but the grant does not cover.
        waba_id: hints.waba_id,
        phone_number_id: hints.phone_number_id,
      });
      setConnection(result.whatsapp);
    } catch (err) {
      // ⚠️ THE CODE IS SPENT EITHER WAY, AND THE REP HAS TO BE TOLD SO. Meta's
      // authorization code is single-use, so "try again" means another trip
      // through the whole popup — not a second click on a button.
      setError(
        err instanceof ApiError
          ? err.message
          : "Could not connect this restaurant's WhatsApp.",
      );
    } finally {
      setBusy(false);
    }
  }

  const status = connection?.status ?? NO_CONNECTION;
  const { label, tone } = STATUS_LABEL[status];
  const stalled = connection !== null && status !== "live";

  return (
    <section className="mt-6 rounded-xl border border-black/10 bg-white p-5 dark:border-white/10 dark:bg-neutral-900">
      <h2 className="mb-4 text-sm font-semibold uppercase tracking-wide text-neutral-500">
        WhatsApp
      </h2>

      <div className="flex flex-wrap items-center gap-3">
        <span className={`rounded-full px-2.5 py-0.5 text-xs ${TONE_CLASS[tone]}`}>
          {label}
        </span>
        {connection?.display_phone_number && (
          <span className="text-sm tabular-nums text-neutral-600 dark:text-neutral-400">
            {connection.display_phone_number}
          </span>
        )}
        {connection?.subscription_verified && (
          <span className="text-xs text-neutral-500">inbound verified</span>
        )}
      </div>

      {error && (
        <p
          role="alert"
          className="mt-4 rounded-lg border border-red-500/30 bg-red-500/10 px-3 py-2 text-sm text-red-700 dark:text-red-300"
        >
          {error}
        </p>
      )}

      {connection?.last_error && (
        <p className="mt-4 rounded-lg border border-amber-500/30 bg-amber-500/10 px-3 py-2 font-mono text-xs text-amber-800 dark:text-amber-300">
          {connection.last_error}
        </p>
      )}

      {stalled && (
        <button
          onClick={retry}
          disabled={busy}
          className="mt-5 rounded-lg border border-black/15 px-4 py-2 text-sm transition hover:bg-black/5 disabled:opacity-50 dark:border-white/15 dark:hover:bg-white/5"
        >
          {busy ? "Finishing…" : "Finish connecting"}
        </button>
      )}

      {/* ⚠️ **ONLY WHEN THERE IS NO ROW AT ALL (§216).** `connection === null`
          is the state the onboarding wizard leaves behind when its popup never
          completed, and it is the only state a fresh popup is the right answer
          to — `stalled` above is a row that needs finishing, not starting.
          Offering both would invite a second WABA onto a connected
          restaurant, which the server refuses with a 409. */}
      {loaded && connection === null && (
        <div className="mt-5 border-t border-black/10 pt-5 dark:border-white/10">
          <p className="text-sm font-medium">Not connected</p>
          <p className="mt-1 text-sm text-neutral-600 dark:text-neutral-400">
            This restaurant has no WhatsApp number, so it cannot receive an
            order. Hand the laptop to the owner — they sign in to Facebook as
            themselves, and the number is linked the moment they finish.
          </p>
          <p className="mt-2 text-xs text-neutral-500">
            The signup can only be used once per attempt. If it fails, the whole
            popup has to be run again.
          </p>
          <div className="mt-4">
            <EmbeddedSignup
              restaurantName={restaurantName}
              onCode={onCode}
              disabled={busy}
            />
          </div>
          {busy && (
            <p className="mt-3 text-sm text-neutral-500">
              Connecting the number…
            </p>
          )}
        </div>
      )}
    </section>
  );
}
