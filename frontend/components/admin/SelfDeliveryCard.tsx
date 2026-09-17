"use client";

import { useState } from "react";

import {
  ApiError,
  SELF_DELIVERY_FEE_CAP_PAISE,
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
 * ⚠️ NULL IS NOT ZERO. Null means nobody has been asked; zero means they were
 * asked and chose free delivery. Conflating them would re-prompt a restaurant
 * that already decided, every single time the page loaded. The server no longer
 * REFUSES a null — it seeds one from `delivery_fee_paise`, the same way
 * migration `c81f4a27e6d3` did for every row that already existed — so this
 * card's job is to let somebody state a number deliberately rather than inherit
 * one.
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
  const configured = restaurant.self_delivery_fee_paise !== null;

  const [editing, setEditing] = useState(false);
  // Held as the typed string, not a number: a controlled number input that
  // coerces on every keystroke fights the operator when they clear it to retype.
  const [fee, setFee] = useState(() => rupees(restaurant.self_delivery_fee_paise));
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const capRupees = SELF_DELIVERY_FEE_CAP_PAISE / 100;
  const parsed = fee.trim() === "" ? NaN : Number(fee);
  const paise = Number.isFinite(parsed) ? Math.round(parsed * 100) : NaN;
  const feeValid =
    Number.isFinite(paise) && paise >= 0 && paise <= SELF_DELIVERY_FEE_CAP_PAISE;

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
                  {restaurant.self_delivery_fee_paise === 0
                    ? "nothing for delivery"
                    : `₹${rupees(restaurant.self_delivery_fee_paise)}`}
                </span>
                .
              </>
            ) : (
              // NULL, stated rather than rendered as "₹0" — different things.
              "This restaurant delivers its own orders. No delivery fee has been chosen, so diners are charged nothing for it."
            )}
          </p>
        </div>
      </div>

      {!editing ? (
        <button
          onClick={() => {
            setFee(rupees(restaurant.self_delivery_fee_paise));
            setEditing(true);
          }}
          className="mt-4 rounded-lg border border-black/15 px-3 py-1.5 text-sm transition hover:bg-black/5 dark:border-white/15 dark:hover:bg-white/5"
        >
          Change delivery fee
        </button>
      ) : null}

      {editing ? (
        <div className="mt-4 rounded-lg border border-black/10 p-4 dark:border-white/10">
          <p className="text-sm font-medium">
            {configured ? "Delivery fee" : "Set a delivery fee"}
          </p>
          <p className="mt-1 text-sm text-neutral-600 dark:text-neutral-400">
            What the diner pays for your own rider. Enter <strong>0</strong> for
            free delivery. Maximum ₹{capRupees}.
          </p>

          <div className="mt-3 flex items-center gap-2">
            <span className="text-sm text-neutral-500">₹</span>
            <input
              value={fee}
              onChange={(event) => setFee(event.target.value)}
              inputMode="decimal"
              autoFocus
              aria-label="Delivery fee in rupees"
              className="w-28 rounded-lg border border-black/15 bg-white px-3 py-2 text-sm tabular-nums dark:border-white/15 dark:bg-neutral-900"
            />
            {fee.trim() !== "" && !feeValid ? (
              <span className="text-sm text-red-700 dark:text-red-300">
                Between ₹0 and ₹{capRupees}.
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
              onClick={() => save({ self_delivery_fee_paise: paise })}
              disabled={!feeValid || busy}
              className="rounded-lg bg-neutral-900 px-4 py-2 text-sm text-white transition hover:bg-neutral-700 disabled:cursor-not-allowed disabled:opacity-50 dark:bg-white dark:text-neutral-900 dark:hover:bg-neutral-200"
            >
              {busy ? "Saving…" : "Save fee"}
            </button>
            <button
              onClick={() => {
                setEditing(false);
                setError(null);
                setFee(rupees(restaurant.self_delivery_fee_paise));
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
