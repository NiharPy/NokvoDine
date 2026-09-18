"use client";

import { useState } from "react";

import {
  ApiError,
  SELF_DELIVERY_PER_KM_CAP_PAISE,
  updateRestaurant,
  type AdminRestaurantDetail,
} from "@/lib/api";

/**
 * What this restaurant charges to deliver with its own rider.
 *
 * ⚠️ IT WAS A SWITCH UNTIL README §145, AND THERE IS NOTHING LEFT TO SWITCH
 * BETWEEN. Every courier is out of rotation, so `self_delivery` is true for
 * every restaurant and `PATCH /api/admin/restaurants/{id}` refuses to set it
 * false. A toggle whose only reachable action is a 400 is worse than no
 * toggle: it invites staff to break a restaurant and then tells them off.
 *
 * ⚠️ IT IS A RATE PER KILOMETRE SINCE README §146. What a diner pays is this
 * times the distance from the kitchen to their door, computed server-side at
 * checkout — so the number typed here is never a bill, and this card says so
 * rather than leaving staff to read "₹8" as what somebody will be charged.
 *
 * ⚠️ NULL IS NOT ZERO. Null means nobody has been asked; zero means they were
 * asked and chose free delivery. Conflating them would re-prompt a restaurant
 * that already decided, every single time the page loaded. Nothing seeds the
 * column any more — §145's seed copied a per-DELIVERY fee in, which §146 made
 * meaningless — so this card is the only place staff can state a rate, and a
 * null one charges diners nothing until they do.
 *
 * ⚠️ THE DELIVERY-WALLET RULE IS GONE WITH THE SWITCH. It refused self-delivery
 * while the wallet held money, because the balance was prepaid to couriers and
 * had to be spent down first; with no couriers that can never happen, so the
 * rule would refuse the only mode there is. A balance is money owed back, and
 * `WalletCard` beside this one is where staff settle it.
 */function rupees(paise: number | null): string {
  if (paise === null) return "";
  return (paise / 100).toString();
}

export default function SelfDeliveryCard({
  restaurant,
  onChange,
}: {
  restaurant: AdminRestaurantDetail;
  onChange: (next: AdminRestaurantDetail) => void;
}) {
  const configured = restaurant.self_delivery_per_km_paise !== null;

  const [editing, setEditing] = useState(false);
  // Held as the typed string, not a number: a controlled number input that
  // coerces on every keystroke fights the operator when they clear it to retype.
  const [fee, setFee] = useState(() => rupees(restaurant.self_delivery_per_km_paise));
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const capRupees = SELF_DELIVERY_PER_KM_CAP_PAISE / 100;
  const parsed = fee.trim() === "" ? NaN : Number(fee);
  const paise = Number.isFinite(parsed) ? Math.round(parsed * 100) : NaN;
  const feeValid =
    Number.isFinite(paise) && paise >= 0 && paise <= SELF_DELIVERY_PER_KM_CAP_PAISE;

  // ⚠️ THE SENTENCE AFTER THE RATE, BUILT HERE RATHER THAN NESTED IN THE JSX.
  // A rate is not a bill, so the card finishes the sum where it can: the
  // radius is the longest trip this kitchen has agreed to make, and that
  // product is the most any diner of theirs can be charged. With no radius set
  // there is no journey to multiply, and saying where the distance is measured
  // from is the most that can honestly be added.
  const rate = restaurant.self_delivery_per_km_paise;
  const radiusKm = restaurant.delivery_radius_km;
  const ceiling =
    rate && radiusKm
      ? ` — up to ₹${rupees(Math.round(rate * radiusKm))} at the ${radiusKm} km edge of their radius.`
      : ", measured in a straight line from the kitchen.";

  async function save(body: Parameters<typeof updateRestaurant>[1]) {
    setBusy(true);
    setError(null);
    try {
      onChange(await updateRestaurant(restaurant.id, body));
      setEditing(false);
    } catch (err) {
      setError(
        err instanceof ApiError ? err.message : "Could not save the change.",
      );
    } finally {
      setBusy(false);
    }
  }

  return (
    <section className="mt-6 rounded-xl border border-emerald-500/40 bg-emerald-500/5 p-5 transition">
      <div className="flex flex-wrap items-start justify-between gap-4">
        <div className="min-w-0">
          <h2 className="text-sm font-semibold uppercase tracking-wide text-neutral-500">
            Delivery
          </h2>
          <p className="mt-2 text-base font-medium">Own delivery person</p>
          <p className="mt-1 max-w-prose text-sm text-neutral-600 dark:text-neutral-400">
            {configured ? (
              <>
                This restaurant delivers its own orders. No courier is quoted or
                booked, and the diner is charged{" "}
                <span className="font-medium tabular-nums">
                  {rate === 0 ? "nothing for delivery" : `₹${rupees(rate)} per km`}
                </span>
                {rate === 0 ? "." : ceiling}
              </>
            ) : (
              // NULL, stated rather than rendered as "₹0/km" — different things.
              "This restaurant delivers its own orders. No delivery rate has been chosen, so diners are charged nothing for it."
            )}
          </p>
        </div>
      </div>

      {!editing ? (
        <button
          onClick={() => {
            setFee(rupees(restaurant.self_delivery_per_km_paise));
            setEditing(true);
          }}
          className="mt-4 rounded-lg border border-black/15 px-3 py-1.5 text-sm transition hover:bg-black/5 dark:border-white/15 dark:hover:bg-white/5"
        >
          Change delivery rate
        </button>
      ) : null}

      {editing ? (
        <div className="mt-4 rounded-lg border border-black/10 p-4 dark:border-white/10">
          <p className="text-sm font-medium">
            {configured ? "Delivery rate" : "Set a delivery rate"}
          </p>
          <p className="mt-1 text-sm text-neutral-600 dark:text-neutral-400">
            What the diner pays <strong>per kilometre</strong> for the
            restaurant&apos;s own rider. Enter <strong>0</strong> for free
            delivery. Maximum ₹{capRupees} per km.
          </p>

          <div className="mt-3 flex items-center gap-2">
            <span className="text-sm text-neutral-500">₹</span>
            <input
              value={fee}
              onChange={(event) => setFee(event.target.value)}
              inputMode="decimal"
              autoFocus
              aria-label="Delivery rate in rupees per kilometre"
              className="w-28 rounded-lg border border-black/15 bg-white px-3 py-2 text-sm tabular-nums dark:border-white/15 dark:bg-neutral-900"
            />
            <span className="text-sm text-neutral-500">per km</span>
            {fee.trim() !== "" && !feeValid ? (
              <span className="text-sm text-red-700 dark:text-red-300">
                Between ₹0 and ₹{capRupees} per km.
              </span>
            ) : null}
          </div>

          {error ? (
            <p role="alert" className="mt-3 text-sm text-red-700 dark:text-red-300">
              {error}
            </p>
          ) : null}

          <div className="mt-4 flex gap-2">
            <button
              onClick={() => save({ self_delivery_per_km_paise: paise })}
              disabled={!feeValid || busy}
              className="rounded-lg bg-neutral-900 px-4 py-2 text-sm text-white transition hover:bg-neutral-700 disabled:cursor-not-allowed disabled:opacity-50 dark:bg-white dark:text-neutral-900 dark:hover:bg-neutral-200"
            >
              {busy ? "Saving…" : "Save rate"}
            </button>
            <button
              onClick={() => {
                setEditing(false);
                setError(null);
                setFee(rupees(restaurant.self_delivery_per_km_paise));
              }}
              disabled={busy}
              className="rounded-lg border border-black/15 px-4 py-2 text-sm transition hover:bg-black/5 disabled:opacity-50 dark:border-white/15 dark:hover:bg-white/5"
            >
              Cancel
            </button>
          </div>
        </div>
      ) : null}

      {error && !editing ? (
        <p role="alert" className="mt-3 text-sm text-red-700 dark:text-red-300">
          {error}
        </p>
      ) : null}
    </section>
  );
}
