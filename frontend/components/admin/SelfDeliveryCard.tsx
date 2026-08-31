"use client";

import { useState } from "react";

import {
  ApiError,
  SELF_DELIVERY_FEE_CAP_PAISE,
  updateRestaurant,
  type AdminRestaurantDetail,
  type Wallet,
} from "@/lib/api";

/**
 * The switch that turns the delivery router off and the restaurant's own rider on.
 *
 * ⚠️ THIS IS NOT THE SAME AS A FLAT DELIVERY FEE, and the card says so out
 * loud because the two are easy to confuse and expensive to confuse. A flat fee
 * still routes: a courier is quoted, chosen by price and booked, and the
 * restaurant absorbs the difference. This turns the machinery off entirely —
 * nobody is quoted, nobody is booked, and no delivery row is written, because
 * the kitchen has a driver standing in it.
 *
 * WHY A CARD AND NOT A ROW IN THE EDIT FORM. It changes how orders are
 * fulfilled, not what the listing says, and it is the one setting a restaurant
 * might flip on a given evening — a driver is on shift or they are not.
 * Burying it behind "Edit" would make a daily decision a four-click one, which
 * is why the brief asked for it to be visible.
 *
 * ⚠️ FIRST TURN-ON ASKS FOR THE FEE, AND THAT IS ENFORCED ON THE SERVER TOO.
 * `PATCH` refuses `self_delivery: true` while the fee column is null, so this
 * panel is the convenient path to a decision the API insists on rather than
 * the only thing standing between a restaurant and an unconfigured charge.
 * Turning it on therefore sends BOTH fields in one request.
 *
 * ⚠️ NULL IS NOT ZERO. Null means nobody has been asked; zero means they were
 * asked and chose free delivery. Conflating them would re-prompt a restaurant
 * that already decided, every single time the page loaded.
 *
 * ⚠️ AND THE SWITCH IS REFUSED WHILE THE DELIVERY WALLET HOLDS MONEY. That is
 * a server rule — the PATCH returns 400 — so this card explains it BEFORE the
 * click rather than surfacing the refusal afterwards. A disabled control with
 * no reason beside it is the same defect as a control that fails silently: the
 * operator is left guessing what would make it work.
 */
function rupees(paise: number | null): string {
  if (paise === null) return "";
  return (paise / 100).toString();
}

export default function SelfDeliveryCard({
  restaurant,
  wallet,
  onChange,
}: {
  restaurant: AdminRestaurantDetail;
  /** `null` when this restaurant is not on prepaid delivery — in which case
   *  the wallet rule does not apply to it at all. */
  wallet: Wallet | null;
  onChange: (next: AdminRestaurantDetail) => void;
}) {
  const configured = restaurant.self_delivery_fee_paise !== null;

  // A positive balance is money committed to couriers. A negative one is money
  // owed, which must not trap them here — the server draws the same line.
  const held = wallet !== null && wallet.balance_paise > 0;
  const blocked = held && !restaurant.self_delivery;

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

  function toggle() {
    if (blocked) return;
    if (restaurant.self_delivery) {
      // Switching OFF keeps the configured fee, so switching back on later
      // does not have to be reconfigured.
      void save({ self_delivery: false });
      return;
    }
    if (!configured) {
      // First time on: ask, then send both fields together.
      setEditing(true);
      return;
    }
    void save({ self_delivery: true });
  }

  const on = restaurant.self_delivery;

  return (
    <section
      className={`mt-6 rounded-xl border p-5 transition ${
        on
          ? "border-emerald-500/40 bg-emerald-500/5"
          : "border-black/10 bg-white dark:border-white/10 dark:bg-neutral-900"
      }`}
    >
      <div className="flex flex-wrap items-start justify-between gap-4">
        <div className="min-w-0">
          <h2 className="text-sm font-semibold uppercase tracking-wide text-neutral-500">
            Delivery
          </h2>
          <p className="mt-2 text-base font-medium">
            {on ? "Own delivery person" : "NOKVO delivery partners"}
          </p>
          <p className="mt-1 max-w-prose text-sm text-neutral-600 dark:text-neutral-400">
            {on ? (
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
              "Orders are routed to the cheapest available courier at the moment the kitchen accepts them."
            )}
          </p>
        </div>

        {/* The switch. A real checkbox underneath, so it is reachable by
            keyboard and announced as a switch rather than being a div that
            happens to look like one. */}
        <label className="flex shrink-0 cursor-pointer items-center gap-3">
          <span className="text-sm text-neutral-600 dark:text-neutral-400">
            {on ? "On" : "Off"}
          </span>
          <span className="relative inline-flex">
            <input
              type="checkbox"
              role="switch"
              checked={on}
              disabled={busy || blocked}
              onChange={toggle}
              aria-label="Use our own delivery person"
              className="peer sr-only"
            />
            <span
              aria-hidden
              className="block h-7 w-12 rounded-full bg-neutral-300 transition peer-checked:bg-emerald-500 peer-focus-visible:ring-2 peer-focus-visible:ring-emerald-500/50 peer-focus-visible:ring-offset-2 peer-disabled:opacity-50 dark:bg-neutral-700"
            />
            <span
              aria-hidden
              className="pointer-events-none absolute left-0.5 top-0.5 block h-6 w-6 rounded-full bg-white shadow transition peer-checked:translate-x-5"
            />
          </span>
        </label>
      </div>

      {blocked ? (
        <p className="mt-4 rounded-lg border border-amber-500/40 bg-amber-500/10 px-3 py-2 text-sm text-amber-800 dark:text-amber-300">
          They can&rsquo;t switch to their own rider yet — their delivery wallet
          still holds{" "}
          <span className="font-medium tabular-nums">
            ₹{(wallet!.balance_paise / 100).toLocaleString("en-IN")}
          </span>
          , which is prepaid for NOKVO&rsquo;s delivery partners. It has to be
          spent down first.
        </p>
      ) : null}

      {on && !editing ? (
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
            {configured ? "Delivery fee" : "Set a delivery fee to switch this on"}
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
              onClick={() =>
                save(
                  // Turning on for the first time sends BOTH, because the API
                  // refuses the switch while the fee is null.
                  on
                    ? { self_delivery_fee_paise: paise }
                    : { self_delivery: true, self_delivery_fee_paise: paise },
                )
              }
              disabled={!feeValid || busy}
              className="rounded-lg bg-neutral-900 px-4 py-2 text-sm text-white transition hover:bg-neutral-700 disabled:cursor-not-allowed disabled:opacity-50 dark:bg-white dark:text-neutral-900 dark:hover:bg-neutral-200"
            >
              {busy ? "Saving…" : on ? "Save fee" : "Turn on"}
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
