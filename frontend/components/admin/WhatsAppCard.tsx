"use client";

import { useCallback, useEffect, useState } from "react";

import {
  ApiError,
  getRestaurantConnection,
  retryWhatsApp,
  type WhatsAppConnection,
} from "@/lib/api";
import { NO_CONNECTION, STATUS_LABEL, TONE_CLASS } from "@/lib/whatsapp";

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
 */
export default function WhatsAppCard({ restaurantId }: { restaurantId: number }) {
  const [connection, setConnection] = useState<WhatsAppConnection | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const load = useCallback(() => {
    let active = true;
    getRestaurantConnection(restaurantId)
      .then((next) => active && setConnection(next))
      .catch((err) => {
        if (!active) return;
        if (err instanceof ApiError && err.status === 409) {
          setConnection(null);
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
    </section>
  );
}
