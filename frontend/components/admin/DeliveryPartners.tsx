"use client";

import { useCallback, useEffect, useState } from "react";

import {
  ApiError,
  addPartner,
  getPartners,
  removePartner,
  updatePartner,
  type DeliveryPartner,
} from "@/lib/api";

/**
 * The riders a self-delivery restaurant sends orders to.
 *
 * WHY IT SITS UNDER THE SWITCH AND NOT IN THE EDIT FORM. README §56 put
 * `self_delivery` on its own card because it is the one setting a kitchen might
 * flip on a given evening. This is the other half of that decision: turning the
 * courier router off is only half an answer, and the half that matters
 * operationally is who gets the message when food is ready.
 *
 * ⚠️ RENDERED ONLY WHEN SELF-DELIVERY IS ON. A rider list on a restaurant
 * routed to couriers is a form that does nothing — nobody would ever be
 * messaged from it — and a console offering an action with no effect is the
 * defect the "Reopen" button was.
 *
 * ⚠️ REMOVING A RIDER DEACTIVATES THEM. The server keeps the row because
 * `delivery_runs.partner_id` is `ON DELETE SET NULL` and a real delete would
 * anonymise every delivery that person made. Inactive riders stay listed, faded,
 * with a "Bring back" button — which is also why re-adding their number
 * reactivates rather than erroring.
 */
export default function DeliveryPartners({
  restaurantId,
  enabled,
}: {
  restaurantId: number;
  enabled: boolean;
}) {
  const [partners, setPartners] = useState<DeliveryPartner[] | null>(null);
  const [name, setName] = useState("");
  const [phone, setPhone] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    try {
      setPartners(await getPartners(restaurantId));
      setError(null);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Could not load riders.");
    }
  }, [restaurantId]);

  useEffect(() => {
    if (!enabled) return;
    void load();
  }, [enabled, load]);

  if (!enabled) return null;

  async function run(action: () => Promise<unknown>) {
    setBusy(true);
    setError(null);
    try {
      await action();
      await load();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Could not save that.");
    } finally {
      setBusy(false);
    }
  }

  // Digits only, matching the server's rule rather than guessing at a looser
  // one — a number this console accepts and the API rejects is a round trip
  // spent to say what could have been said here.
  const digits = phone.replace(/\s/g, "");
  const phoneValid = /^\d{8,15}$/.test(digits);
  const canAdd = name.trim().length > 0 && phoneValid && !busy;

  return (
    <section className="mt-6 rounded-xl border border-black/10 bg-white p-5 dark:border-white/10 dark:bg-neutral-900">
      <h2 className="text-sm font-semibold uppercase tracking-wide text-neutral-500">
        Delivery riders
      </h2>
      <p className="mt-2 max-w-prose text-sm text-neutral-600 dark:text-neutral-400">
        When the kitchen marks an order <strong>Ready</strong>, the rider gets a
        WhatsApp message with a link. They tap <strong>Start delivery</strong>,
        follow the directions, and mark it delivered — the order status follows
        them.
      </p>

      {partners === null ? (
        <p className="mt-4 text-sm text-neutral-500">Loading riders…</p>
      ) : partners.length === 0 ? (
        <p className="mt-4 text-sm text-neutral-500">
          No riders yet. Orders will sit at <strong>Ready</strong> until somebody
          in the kitchen moves them.
        </p>
      ) : (
        <ul className="mt-4 divide-y divide-black/5 dark:divide-white/5">
          {partners.map((partner) => (
            <li
              key={partner.id}
              className={`flex flex-wrap items-center justify-between gap-3 py-3 ${
                partner.active ? "" : "opacity-55"
              }`}
            >
              <div className="min-w-0">
                <p className="truncate text-sm font-medium">
                  {partner.name}
                  {!partner.active && (
                    <span className="ml-2 rounded-full border border-neutral-500/40 px-2 py-0.5 text-xs font-normal text-neutral-500">
                      Off the roster
                    </span>
                  )}
                </p>
                <p className="text-sm tabular-nums text-neutral-500">
                  +{partner.phone}
                </p>
              </div>
              <button
                onClick={() =>
                  run(() =>
                    partner.active
                      ? removePartner(restaurantId, partner.id)
                      : updatePartner(restaurantId, partner.id, { active: true }),
                  )
                }
                disabled={busy}
                className="shrink-0 rounded-lg border border-black/15 px-3 py-1.5 text-sm transition hover:bg-black/5 disabled:opacity-50 dark:border-white/15 dark:hover:bg-white/5"
              >
                {partner.active ? "Remove" : "Bring back"}
              </button>
            </li>
          ))}
        </ul>
      )}

      <div className="mt-5 flex flex-wrap items-end gap-2 border-t border-black/5 pt-4 dark:border-white/5">
        <label className="flex flex-col gap-1">
          <span className="text-xs text-neutral-500">Name</span>
          <input
            value={name}
            onChange={(event) => setName(event.target.value)}
            placeholder="Ravi"
            className="w-40 rounded-lg border border-black/15 bg-white px-3 py-2 text-sm dark:border-white/15 dark:bg-neutral-900"
          />
        </label>
        <label className="flex flex-col gap-1">
          <span className="text-xs text-neutral-500">WhatsApp number</span>
          <input
            value={phone}
            onChange={(event) => setPhone(event.target.value)}
            inputMode="numeric"
            placeholder="9876543210"
            className="w-48 rounded-lg border border-black/15 bg-white px-3 py-2 text-sm tabular-nums dark:border-white/15 dark:bg-neutral-900"
          />
        </label>
        <button
          onClick={() =>
            run(async () => {
              await addPartner(restaurantId, {
                name: name.trim(),
                phone: digits,
              });
              setName("");
              setPhone("");
            })
          }
          disabled={!canAdd}
          className="rounded-lg bg-neutral-900 px-4 py-2 text-sm text-white transition hover:bg-neutral-700 disabled:cursor-not-allowed disabled:opacity-50 dark:bg-white dark:text-neutral-900 dark:hover:bg-neutral-200"
        >
          {busy ? "Saving…" : "Add rider"}
        </button>
        {phone.trim() !== "" && !phoneValid && (
          <span className="self-center text-sm text-red-700 dark:text-red-300">
            Digits only, 8–15 of them. The country code is added for you.
          </span>
        )}
      </div>

      {error && (
        <p role="alert" className="mt-3 text-sm text-red-700 dark:text-red-300">
          {error}
        </p>
      )}
    </section>
  );
}
