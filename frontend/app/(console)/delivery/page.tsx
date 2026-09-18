"use client";

import { useEffect, useState } from "react";

import { PageHeader } from "@/components/PageHeader";
import { paiseToRupeeInput, parseRupeesToPaise } from "@/lib/money";
import {
  ApiError,
  SELF_DELIVERY_PER_KM_CAP_PAISE,
  addRider,
  getDeliverySettings,
  listRiders,
  removeRider,
  updateRider,
  setDeliveryMode,
  type DeliverySettings,
  type Rider,
} from "@/lib/api";

/**
 * Who delivers, and what the kitchen charges per kilometre to do it.
 *
 * ⚠️ THIS PAGE USED TO BE MOSTLY A COURIER ACCOUNT, AND IS NOW ENTIRELY
 * IN-HOUSE (README §145). Gone with the couriers: the mode toggle, the
 * "delivery partner" connect form, the callback-URL panel, and the courier
 * wallet readout — about 440 lines, recoverable from git if couriers ever come
 * back. Nothing on this page names a third party any more, deliberately: an
 * owner reading a courier's name here would reasonably conclude that somebody
 * else might carry their food, and nobody else will.
 *
 * ⚠️ THE CONNECT FORM WAS REMOVED RATHER THAN DISABLED, WHICH IS NOT THIS
 * CODEBASE'S USUAL ANSWER. README §73 keeps unused couriers configuration-
 * gated precisely so nothing has to be deleted — and the ADAPTERS still follow
 * that rule: `app/delivery/*.py`, their tests and every `courier_accounts` row
 * survive untouched. A form is different. It asks an owner to go and fetch API
 * credentials, type them in, and wait for a probe that can now never book
 * anything; leaving it reachable would spend a restaurant's afternoon on a
 * dead end.
 *
 * ⚠️ THE WALLET WARNING ON `/orders` IS A DIFFERENT WALLET AND IS UNAFFECTED.
 * That one is `delivery_wallets` (README §58) — NOKVO-custodied and
 * Razorpay-funded. The wallet that used to appear on THIS page lived on the
 * restaurant's own courier account. Confusing the two was the one mistake this
 * page existed to make impossible; there is now only one of them left.
 *
 * ⚠️ THE FEE IS A RATE PER KILOMETRE (README §146). What the owner types here
 * is never what a diner pays: the server multiplies it by the distance to the
 * door at checkout. That is why this card states the radius — a rate alone
 * does not tell anybody what their diners will be charged.
 *
 * Same conventions as the rest of this console: plain `useState`/`useEffect`,
 * no optimistic updates — every mutation replaces state with what the server
 * actually saved.
 */
function rupees(paise: number | null): string {
  if (paise === null) return "";
  return paiseToRupeeInput(paise).replace(/\.00$/, "");
}

const errorMessage = (err: unknown, fallback: string) =>
  err instanceof ApiError ? err.message : fallback;

export default function DeliveryPage() {
  const [settings, setSettings] = useState<DeliverySettings | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let active = true;
    getDeliverySettings()
      .then((next) => {
        if (!active) return;
        setSettings(next);
        setError(null);
      })
      .catch((err) => {
        if (!active) return;
        if (err instanceof ApiError && err.status === 409) return;
        setError(errorMessage(err, "Could not load your delivery settings."));
      });
    return () => {
      active = false;
    };
  }, []);

  return (
    <>
      <PageHeader
        title="Delivery"
        subtitle="Your riders, and what you charge diners for delivery."
      />

      {error && (
        <p
          role="alert"
          className="mb-5 rounded-lg border border-red-500/30 bg-red-500/10 px-3 py-2 text-sm text-red-700 dark:text-red-300"
        >
          {error}
        </p>
      )}

      {!settings && !error && <p className="text-sm text-neutral-500">Loading…</p>}

      {settings && (
        <>
          <DeliveryFeeCard settings={settings} onChange={setSettings} />
          {/* ⚠️ NO LONGER CONDITIONAL, AND THE COURIER CARD BELOW IT IS GONE
              (README §145). The roster used to be hidden unless in-house
              delivery was on, because it was meaningless to a restaurant a
              courier delivered for. Every restaurant is in-house now, so the
              condition could only ever hide the page's most important
              control. */}
          <RidersCard />
        </>
      )}
    </>
  );
}

// ------------------------------------------------------------- who delivers

/**
 * What the kitchen charges to deliver, per kilometre. NOT a mode switch.
 *
 * ⚠️ THE TOGGLE IS GONE (README §145), AND SO IS THE WALLET HOLD IT OBEYED.
 * This card used to flip between "your own rider" and a courier, and to be
 * blocked from moving in-house while the delivery wallet still held money. No
 * courier is in rotation now, so there is one mode: a switch with nothing on
 * the other side is a control that can only be used to break the restaurant,
 * and `PATCH /api/delivery/mode` refuses `self_delivery: false` outright.
 *
 * `settings.wallet_hold` therefore goes unread here. The field is still served
 * — `app/api/courier.py:_settings_out` computes it behind `if not
 * self_delivery`, which is now never true — so it arrives null and there is
 * nothing to show.
 *
 * ⚠️ IT SHOWS AN EXAMPLE, NOT JUST A RATE (README §146). "₹10/km" is a rule,
 * and the question an owner is actually answering is "what will my diners
 * pay?" — so the card works one sum for them, over their own delivery radius,
 * which is the longest journey they have agreed to make. The example is
 * arithmetic for display only; every real bill is computed server-side by
 * `app/delivery/pricing.py`.
 */
function DeliveryFeeCard({
  settings,
  onChange,
}: {
  settings: DeliverySettings;
  onChange: (next: DeliverySettings) => void;
}) {
  const configured = settings.self_delivery_per_km_paise !== null;

  // ⚠️ OPENS EDITING WHEN NO RATE HAS EVER BEEN SET. With the toggle gone,
  // nothing else would ever prompt for one — and since README §146 nothing on
  // the server seeds one either, so a restaurant with a NULL rate is charging
  // its diners nothing for delivery while believing otherwise.
  const [editing, setEditing] = useState(!configured);
  const [fee, setFee] = useState(() => rupees(settings.self_delivery_per_km_paise));
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const capRupees = SELF_DELIVERY_PER_KM_CAP_PAISE / 100;
  const paise = parseRupeesToPaise(fee);
  const feeValid = paise !== null && paise <= SELF_DELIVERY_PER_KM_CAP_PAISE;
  // The longest trip this kitchen has agreed to make, so the worked example
  // below is the WORST case rather than a flattering one. Null radius means
  // nothing has been set, and then there is no journey to multiply by.
  const radiusKm = settings.delivery_radius_km;

  async function save(body: Parameters<typeof setDeliveryMode>[0]) {
    setBusy(true);
    setError(null);
    try {
      onChange(await setDeliveryMode(body));
      setEditing(false);
    } catch (err) {
      setError(errorMessage(err, "Could not save that change."));
    } finally {
      setBusy(false);
    }
  }

  return (
    <section className="rounded-xl border border-emerald-500/40 bg-emerald-500/5 p-5 transition">
      <div className="flex flex-wrap items-start justify-between gap-4">
        <div className="min-w-0">
          <h2 className="text-sm font-semibold uppercase tracking-wide text-neutral-500">
            Who delivers
          </h2>
          <p className="mt-2 text-base font-medium">Your own rider</p>
          <p className="mt-1 max-w-prose text-sm text-neutral-600 dark:text-neutral-400">
            {configured ? (
              <>
                Nobody is quoted or booked. Diners are charged{" "}
                <span className="font-medium tabular-nums">
                  {settings.self_delivery_per_km_paise === 0
                    ? "nothing for delivery"
                    : `₹${rupees(settings.self_delivery_per_km_paise)} per km`}
                </span>{" "}
                {settings.self_delivery_per_km_paise === 0
                  ? "for delivery."
                  : "from your kitchen to their door."}
              </>
            ) : (
              // The NULL case, stated rather than rendered as "₹0/km" — those
              // are different things and only one of them was chosen.
              "Nobody is quoted or booked. Set what you charge per kilometre — until you do, diners are charged nothing for delivery."
            )}
          </p>

          {/* ⚠️ THE SUM, NOT JUST THE RATE. An owner can price a rate they can
              picture; "₹10/km" only becomes a decision once it is "₹80 to the
              far edge of where I deliver". Shown only when both numbers exist —
              a radius nobody has set has no journey to multiply. */}
          {configured &&
            !!settings.self_delivery_per_km_paise &&
            !!radiusKm && (
              <p className="mt-2 max-w-prose text-sm text-neutral-500">
                A diner {radiusKm} km away — the edge of where you deliver —
                pays{" "}
                <span className="font-medium tabular-nums">
                  ₹
                  {rupees(
                    Math.round(settings.self_delivery_per_km_paise * radiusKm),
                  )}
                </span>
                . Distance is measured in a straight line from your kitchen.
              </p>
            )}
        </div>
      </div>

      {!editing && (
        <button
          onClick={() => {
            setFee(rupees(settings.self_delivery_per_km_paise));
            setEditing(true);
          }}
          className="mt-4 rounded-lg border border-black/15 px-3 py-1.5 text-sm transition hover:bg-black/5 dark:border-white/15 dark:hover:bg-white/5"
        >
          Change delivery rate
        </button>
      )}

      {editing && (
        <div className="mt-4 rounded-lg border border-black/10 p-4 dark:border-white/10">
          <p className="text-sm font-medium">
            {configured ? "Delivery rate" : "Set a delivery rate"}
          </p>
          <p className="mt-1 text-sm text-neutral-600 dark:text-neutral-400">
            What a diner pays <strong>per kilometre</strong> for your own rider.
            Enter <strong>0</strong> for free delivery. Maximum ₹{capRupees} per
            km.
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
            {fee.trim() !== "" && !feeValid && (
              <span className="text-sm text-red-700 dark:text-red-300">
                Between ₹0 and ₹{capRupees} per km.
              </span>
            )}
          </div>

          {/* The same sum as above, live, so the rate being typed is read as
              the bill it produces rather than as a number in a box. */}
          {feeValid && !!paise && !!radiusKm && (
            <p className="mt-2 text-sm text-neutral-500">
              ₹{rupees(Math.round(paise * radiusKm))} to a diner {radiusKm} km
              away; ₹{rupees(Math.round(paise * 2))} to one 2 km away.
            </p>
          )}

          {error && (
            <p role="alert" className="mt-3 text-sm text-red-700 dark:text-red-300">
              {error}
            </p>
          )}

          <div className="mt-4 flex gap-2">
            <button
              onClick={() =>
                // `self_delivery: true` is still sent explicitly. The endpoint
                // requires it — it refuses false and has no "leave it as is"
                // case — and saying it here keeps this request valid on its own
                // rather than relying on the column's default.
                paise !== null &&
                save({ self_delivery: true, self_delivery_per_km_paise: paise })
              }
              disabled={!feeValid || busy}
              className="rounded-lg bg-neutral-900 px-4 py-2 text-sm text-white transition hover:bg-neutral-700 disabled:cursor-not-allowed disabled:opacity-50 dark:bg-white dark:text-neutral-900 dark:hover:bg-neutral-200"
            >
              {busy ? "Saving…" : "Save rate"}
            </button>
            <button
              onClick={() => {
                setEditing(false);
                setError(null);
                setFee(rupees(settings.self_delivery_per_km_paise));
              }}
              disabled={busy}
              className="rounded-lg border border-black/15 px-4 py-2 text-sm transition hover:bg-black/5 disabled:opacity-50 dark:border-white/15 dark:hover:bg-white/5"
            >
              Cancel
            </button>
          </div>
        </div>
      )}

      {error && !editing && (
        <p role="alert" className="mt-3 text-sm text-red-700 dark:text-red-300">
          {error}
        </p>
      )}
    </section>
  );
}


// ---------------------------------------------------------------- your riders

/**
 * The restaurant's own riders — added here, by them, and nowhere else.
 *
 * ⚠️ "RIDERS", NOT "DELIVERY PARTNERS". The card that used to sit below this
 * one was a courier LOGIN with a wallet attached; these are people. The API
 * says `riders` for the same reason this component does, even though the table
 * is still `delivery_partners` — see `app/schemas/rider.py`.
 *
 * ⚠️ REMOVING DEACTIVATES. A run names the rider who took it, so erasing the
 * row would erase who carried forty orders. Deactivated riders stay listed,
 * which is what makes "bring them back" offerable at all.
 */
function RidersCard() {
  const [riders, setRiders] = useState<Rider[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [name, setName] = useState("");
  const [phone, setPhone] = useState("");
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    let active = true;
    listRiders()
      .then((next) => {
        if (!active) return;
        setRiders(next);
        setError(null);
      })
      .catch((err) => {
        if (!active) return;
        // An account not yet linked to a restaurant is a 409, and the page
        // above already says so. Staying silent beats saying it twice.
        if (err instanceof ApiError && err.status === 409) return;
        setError(errorMessage(err, "Could not load your riders."));
      });
    return () => {
      active = false;
    };
  }, []);

  async function run(action: () => Promise<Rider>) {
    setBusy(true);
    setError(null);
    try {
      const saved = await action();
      // Re-read rather than splice: adding a number that was deactivated
      // REACTIVATES the existing row instead of creating one, so appending
      // would show the same person twice.
      setRiders(await listRiders());
      return saved;
    } catch (err) {
      setError(errorMessage(err, "That didn't go through."));
      return null;
    } finally {
      setBusy(false);
    }
  }

  async function submit(event: React.FormEvent) {
    event.preventDefault();
    const cleaned = phone.replace(/\D/g, "");
    if (!name.trim() || !cleaned) return;
    const saved = await run(() => addRider({ name: name.trim(), phone: cleaned }));
    if (saved) {
      setName("");
      setPhone("");
    }
  }

  const active = riders?.filter((r) => r.active) ?? [];
  const past = riders?.filter((r) => !r.active) ?? [];

  return (
    <section className="mt-6 rounded-xl border border-black/10 bg-white p-5 dark:border-white/10 dark:bg-neutral-900">
      <h2 className="text-sm font-semibold uppercase tracking-wide text-neutral-500">
        Your riders
      </h2>
      <p className="mt-2 text-sm text-neutral-600 dark:text-neutral-400">
        Whoever is on this list can be sent an order. They get a link on
        WhatsApp — no app to install, nothing to sign in to.
      </p>

      {error && (
        <p
          role="alert"
          className="mt-3 rounded-lg border border-red-500/30 bg-red-500/10 px-3 py-2 text-sm text-red-700 dark:text-red-300"
        >
          {error}
        </p>
      )}

      {riders === null && !error && (
        <p className="mt-3 text-sm text-neutral-500">Loading…</p>
      )}

      {riders !== null && (
        <>
          {active.length === 0 && past.length === 0 ? (
            <p className="mt-4 rounded-lg border border-dashed border-black/10 px-3 py-4 text-sm text-neutral-500 dark:border-white/10">
              Nobody yet. Add the person who takes your orders out.
            </p>
          ) : (
            <ul className="mt-4 divide-y divide-black/5 dark:divide-white/5">
              {[...active, ...past].map((rider) => (
                <li
                  key={rider.id}
                  className="flex flex-wrap items-center gap-x-3 gap-y-1 py-2.5"
                >
                  <span
                    className={
                      rider.active
                        ? "text-sm font-medium"
                        : "text-sm font-medium text-neutral-400 line-through"
                    }
                  >
                    {rider.name}
                  </span>
                  <span className="text-sm tabular-nums text-neutral-500">
                    +{rider.phone}
                  </span>
                  {!rider.active && (
                    <span className="rounded-full bg-neutral-100 px-2.5 py-0.5 text-xs text-neutral-500 dark:bg-neutral-800">
                      Off the roster
                    </span>
                  )}
                  <button
                    type="button"
                    disabled={busy}
                    onClick={() =>
                      run(() =>
                        rider.active
                          ? removeRider(rider.id)
                          : updateRider(rider.id, { active: true }),
                      )
                    }
                    className="ml-auto rounded-lg border border-black/10 px-3 py-1 text-sm hover:bg-black/5 disabled:opacity-50 dark:border-white/15 dark:hover:bg-white/5"
                  >
                    {rider.active ? "Remove" : "Bring back"}
                  </button>
                </li>
              ))}
            </ul>
          )}

          <form onSubmit={submit} className="mt-4 flex flex-wrap items-end gap-3">
            <label className="flex-1 basis-40 text-sm">
              <span className="text-neutral-600 dark:text-neutral-400">Name</span>
              <input
                value={name}
                onChange={(e) => setName(e.target.value)}
                maxLength={120}
                placeholder="Ravi"
                className="mt-1 w-full rounded-lg border border-black/10 bg-transparent px-3 py-2 text-sm dark:border-white/15"
              />
            </label>
            <label className="flex-1 basis-40 text-sm">
              <span className="text-neutral-600 dark:text-neutral-400">
                WhatsApp number
              </span>
              <input
                value={phone}
                onChange={(e) => setPhone(e.target.value)}
                inputMode="numeric"
                maxLength={15}
                placeholder="9876543210"
                className="mt-1 w-full rounded-lg border border-black/10 bg-transparent px-3 py-2 text-sm tabular-nums dark:border-white/15"
              />
            </label>
            <button
              type="submit"
              disabled={busy || !name.trim() || !phone.replace(/\D/g, "")}
              className="rounded-lg bg-neutral-900 px-4 py-2 text-sm font-medium text-white disabled:opacity-50 dark:bg-white dark:text-neutral-900"
            >
              Add rider
            </button>
          </form>
          <p className="mt-2 text-xs text-neutral-500">
            Ten digits is enough — the country code is added for you.
          </p>
        </>
      )}
    </section>
  );
}
