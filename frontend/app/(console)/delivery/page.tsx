"use client";

import { useEffect, useState } from "react";

import { PageHeader } from "@/components/PageHeader";
import PlacesAutocomplete from "@/components/PlacesAutocomplete";
import { paiseToRupeeInput, parseRupeesToPaise } from "@/lib/money";
import {
  ApiError,
  SELF_DELIVERY_FEE_CAP_PAISE,
  connectDeliveryPartner,
  disconnectDeliveryPartner,
  getDeliverySettings,
  probeDeliveryPartner,
  setDeliveryMode,
  setDeliveryPartnerEnabled,
  type DeliveryPartnerAccount,
  type DeliverySettings,
} from "@/lib/api";

/**
 * Who delivers, and — if it is Pidge — the account that books it.
 *
 * ⚠️ NOT THE SAME WALLET AS `/orders`' BANNER. That one is `delivery_wallets`
 * (README §58) — NOKVO-custodied, Razorpay-funded, and unrelated to this
 * page. The wallet down in "Pidge wallet" below lives on the restaurant's OWN
 * Pidge account; NOKVO holds the credentials to book with and never the
 * money. Confusing the two is the one mistake this page exists to make
 * impossible.
 *
 * ⚠️ THE PASSWORD IS NEVER READ BACK. `DeliverySettings.partner` carries a
 * masked username and nothing else that could reconstruct a login — see
 * `lib/api.ts`'s comment on `DeliveryPartnerAccount`.
 *
 * Same conventions as the rest of this console: plain `useState`/`useEffect`,
 * no optimistic updates — every mutation replaces state with what the server
 * actually saved — and the accessible switch pattern already used for the
 * WhatsApp bot toggle and the staff console's self-delivery card.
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
        subtitle="Who carries your orders, and the account that books them."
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
          <ModeCard settings={settings} onChange={setSettings} />
          <PartnerCard settings={settings} onChange={setSettings} />
        </>
      )}
    </>
  );
}

// ------------------------------------------------------------- who delivers

function ModeCard({
  settings,
  onChange,
}: {
  settings: DeliverySettings;
  onChange: (next: DeliverySettings) => void;
}) {
  const configured = settings.self_delivery_fee_paise !== null;
  const on = settings.self_delivery;
  // Switching TO in-house is what the server refuses while the (unrelated,
  // NOKVO-custodied) delivery wallet still holds money — see the page
  // docstring. Switching back to Pidge is never blocked by it.
  const blocked = !on && settings.wallet_hold !== null;

  const [editing, setEditing] = useState(false);
  const [fee, setFee] = useState(() => rupees(settings.self_delivery_fee_paise));
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const capRupees = SELF_DELIVERY_FEE_CAP_PAISE / 100;
  const paise = parseRupeesToPaise(fee);
  const feeValid = paise !== null && paise <= SELF_DELIVERY_FEE_CAP_PAISE;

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

  function toggle() {
    if (blocked) return;
    if (on) {
      // Switching OFF keeps the configured fee, so switching back on later
      // does not have to be reconfigured.
      void save({ self_delivery: false });
      return;
    }
    if (!configured) {
      setEditing(true);
      return;
    }
    void save({ self_delivery: true });
  }

  return (
    <section
      className={`rounded-xl border p-5 transition ${
        on
          ? "border-emerald-500/40 bg-emerald-500/5"
          : "border-black/10 bg-white dark:border-white/10 dark:bg-neutral-900"
      }`}
    >
      <div className="flex flex-wrap items-start justify-between gap-4">
        <div className="min-w-0">
          <h2 className="text-sm font-semibold uppercase tracking-wide text-neutral-500">
            Who delivers
          </h2>
          <p className="mt-2 text-base font-medium">
            {on ? "Your own rider" : "Pidge"}
          </p>
          <p className="mt-1 max-w-prose text-sm text-neutral-600 dark:text-neutral-400">
            {on ? (
              <>
                Nobody is quoted or booked. Diners are charged{" "}
                <span className="font-medium tabular-nums">
                  {settings.self_delivery_fee_paise === 0
                    ? "nothing for delivery"
                    : `₹${rupees(settings.self_delivery_fee_paise)}`}
                </span>{" "}
                for delivery.
              </>
            ) : (
              "Orders are booked with your Pidge account when the kitchen accepts them."
            )}
          </p>
        </div>

        <label className="flex shrink-0 cursor-pointer items-center gap-3">
          <span className="text-sm text-neutral-600 dark:text-neutral-400">
            {on ? "Own rider" : "Pidge"}
          </span>
          <span className="relative inline-flex">
            <input
              type="checkbox"
              role="switch"
              checked={on}
              disabled={busy || blocked}
              onChange={toggle}
              aria-label="Deliver with your own rider instead of Pidge"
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

      {blocked && settings.wallet_hold && (
        <p className="mt-4 rounded-lg border border-amber-500/40 bg-amber-500/10 px-3 py-2 text-sm text-amber-800 dark:text-amber-300">
          {settings.wallet_hold.message}
        </p>
      )}

      {on && !editing && (
        <button
          onClick={() => {
            setFee(rupees(settings.self_delivery_fee_paise));
            setEditing(true);
          }}
          className="mt-4 rounded-lg border border-black/15 px-3 py-1.5 text-sm transition hover:bg-black/5 dark:border-white/15 dark:hover:bg-white/5"
        >
          Change delivery fee
        </button>
      )}

      {editing && (
        <div className="mt-4 rounded-lg border border-black/10 p-4 dark:border-white/10">
          <p className="text-sm font-medium">
            {configured ? "Delivery fee" : "Set a delivery fee to switch this on"}
          </p>
          <p className="mt-1 text-sm text-neutral-600 dark:text-neutral-400">
            What a diner pays for your own rider. Enter <strong>0</strong> for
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
            {fee.trim() !== "" && !feeValid && (
              <span className="text-sm text-red-700 dark:text-red-300">
                Between ₹0 and ₹{capRupees}.
              </span>
            )}
          </div>

          {error && (
            <p role="alert" className="mt-3 text-sm text-red-700 dark:text-red-300">
              {error}
            </p>
          )}

          <div className="mt-4 flex gap-2">
            <button
              onClick={() =>
                // `self_delivery` is always sent, on or off: unlike the staff
                // console's PATCH, this endpoint IS the switch, so there is no
                // "leave it as is" case for the field the button exists to set.
                paise !== null &&
                save({ self_delivery: true, self_delivery_fee_paise: paise })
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
                setFee(rupees(settings.self_delivery_fee_paise));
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

// -------------------------------------------------------- delivery partner

function PartnerCard({
  settings,
  onChange,
}: {
  settings: DeliverySettings;
  onChange: (next: DeliverySettings) => void;
}) {
  const partner = settings.partner;
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function run(action: () => Promise<DeliverySettings>) {
    setBusy(true);
    setError(null);
    try {
      onChange(await action());
    } catch (err) {
      setError(errorMessage(err, "That didn't go through."));
    } finally {
      setBusy(false);
    }
  }

  return (
    <section className="mt-6 rounded-xl border border-black/10 bg-white p-5 dark:border-white/10 dark:bg-neutral-900">
      <h2 className="text-sm font-semibold uppercase tracking-wide text-neutral-500">
        Delivery partner
      </h2>

      {!partner ? (
        <ConnectForm onConnected={onChange} />
      ) : (
        <>
          <div className="mt-3 flex flex-wrap items-center gap-3">
            <span className="text-base font-medium">Pidge</span>
            <span className="rounded-full bg-neutral-100 px-2.5 py-0.5 text-xs text-neutral-600 dark:bg-neutral-800 dark:text-neutral-400">
              {partner.username_masked}
            </span>
            {partner.enabled ? (
              <span className="rounded-full bg-emerald-500/10 px-2.5 py-0.5 text-xs text-emerald-700 dark:text-emerald-300">
                Enabled
              </span>
            ) : (
              <span className="rounded-full bg-neutral-100 px-2.5 py-0.5 text-xs text-neutral-500 dark:bg-neutral-800">
                Connected, not enabled
              </span>
            )}
          </div>

          {partner.last_error && (
            <p className="mt-3 text-sm text-red-700 dark:text-red-300">
              {partner.last_error}
            </p>
          )}

          {partner.circuit_open_until && (
            <p className="mt-3 rounded-lg border border-amber-500/40 bg-amber-500/10 px-3 py-2 text-sm text-amber-800 dark:text-amber-300">
              Pidge has refused a few bookings in a row and is being given a
              short break. It will be tried again automatically.
            </p>
          )}

          <div className="mt-4 flex flex-wrap gap-2">
            <button
              onClick={() => run(() => setDeliveryPartnerEnabled(!partner.enabled))}
              disabled={busy}
              className="rounded-lg border border-black/15 px-3 py-1.5 text-sm transition hover:bg-black/5 disabled:opacity-50 dark:border-white/15 dark:hover:bg-white/5"
            >
              {partner.enabled ? "Disable" : "Enable"}
            </button>
            <button
              onClick={() => run(disconnectDeliveryPartner)}
              disabled={busy}
              className="rounded-lg px-3 py-1.5 text-sm text-red-600 transition hover:bg-red-500/10 disabled:opacity-50"
            >
              Disconnect
            </button>
          </div>

          {error && (
            <p role="alert" className="mt-3 text-sm text-red-700 dark:text-red-300">
              {error}
            </p>
          )}

          {partner && <WalletSection partner={partner} onChange={onChange} />}
        </>
      )}
    </section>
  );
}

function ConnectForm({
  onConnected,
}: {
  onConnected: (next: DeliverySettings) => void;
}) {
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [city, setCity] = useState("");
  const [state, setState] = useState("");
  const [pincode, setPincode] = useState("");
  const [radiusKm, setRadiusKm] = useState("8");
  const [latitude, setLatitude] = useState<number | undefined>(undefined);
  const [longitude, setLongitude] = useState<number | undefined>(undefined);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const valid = username.trim() !== "" && password.trim() !== "";

  async function connect() {
    if (!valid || busy) return;
    setBusy(true);
    setError(null);
    try {
      const radius = Number(radiusKm);
      const next = await connectDeliveryPartner({
        username: username.trim(),
        password,
        city: city.trim() || undefined,
        state: state.trim() || undefined,
        pincode: pincode.trim() || undefined,
        radius_km: Number.isFinite(radius) && radius > 0 ? radius : undefined,
        latitude,
        longitude,
      });
      onConnected(next);
      setPassword("");
    } catch (err) {
      setError(errorMessage(err, "Pidge would not accept those credentials."));
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="mt-3">
      <p className="max-w-prose text-sm text-neutral-600 dark:text-neutral-400">
        Connect your own Pidge business account. Your username and password go
        straight to Pidge to prove they work — NOKVO stores them encrypted and
        never shows the password again.
      </p>

      <div className="mt-4 grid max-w-md gap-3 sm:grid-cols-2">
        <label className="text-sm sm:col-span-2">
          <span className="text-neutral-600 dark:text-neutral-400">
            Pidge username
          </span>
          <input
            value={username}
            onChange={(event) => setUsername(event.target.value)}
            className="mt-1 w-full rounded-lg border border-black/15 bg-white px-3 py-2 text-sm dark:border-white/15 dark:bg-neutral-900"
          />
        </label>
        <label className="text-sm sm:col-span-2">
          <span className="text-neutral-600 dark:text-neutral-400">
            Pidge password
          </span>
          <input
            type="password"
            value={password}
            onChange={(event) => setPassword(event.target.value)}
            className="mt-1 w-full rounded-lg border border-black/15 bg-white px-3 py-2 text-sm dark:border-white/15 dark:bg-neutral-900"
          />
        </label>
        <label className="text-sm sm:col-span-2">
          <span className="text-neutral-600 dark:text-neutral-400">
            Where you deliver from
          </span>
          <PlacesAutocomplete
            onSelect={(details) => {
              setLatitude(details.latitude);
              setLongitude(details.longitude);
              if (details.city) setCity(details.city);
              if (details.state) setState(details.state);
              if (details.pincode) setPincode(details.pincode);
            }}
          />
        </label>
        <label className="text-sm">
          <span className="text-neutral-600 dark:text-neutral-400">City</span>
          <input
            value={city}
            onChange={(event) => setCity(event.target.value)}
            className="mt-1 w-full rounded-lg border border-black/15 bg-white px-3 py-2 text-sm dark:border-white/15 dark:bg-neutral-900"
          />
        </label>
        <label className="text-sm">
          <span className="text-neutral-600 dark:text-neutral-400">State</span>
          <input
            value={state}
            onChange={(event) => setState(event.target.value)}
            className="mt-1 w-full rounded-lg border border-black/15 bg-white px-3 py-2 text-sm dark:border-white/15 dark:bg-neutral-900"
          />
        </label>
        <label className="text-sm">
          <span className="text-neutral-600 dark:text-neutral-400">Pincode</span>
          <input
            value={pincode}
            onChange={(event) => setPincode(event.target.value)}
            className="mt-1 w-full rounded-lg border border-black/15 bg-white px-3 py-2 text-sm tabular-nums dark:border-white/15 dark:bg-neutral-900"
          />
        </label>
        <label className="text-sm">
          <span className="text-neutral-600 dark:text-neutral-400">
            Delivery radius (km)
          </span>
          <input
            value={radiusKm}
            onChange={(event) => setRadiusKm(event.target.value)}
            inputMode="decimal"
            className="mt-1 w-full rounded-lg border border-black/15 bg-white px-3 py-2 text-sm tabular-nums dark:border-white/15 dark:bg-neutral-900"
          />
        </label>
      </div>

      {error && (
        <p role="alert" className="mt-3 text-sm text-red-700 dark:text-red-300">
          {error}
        </p>
      )}

      <button
        onClick={connect}
        disabled={!valid || busy}
        className="mt-4 rounded-lg bg-neutral-900 px-4 py-2 text-sm text-white transition hover:bg-neutral-700 disabled:cursor-not-allowed disabled:opacity-50 dark:bg-white dark:text-neutral-900 dark:hover:bg-neutral-200"
      >
        {busy ? "Checking with Pidge…" : "Connect Pidge"}
      </button>
    </div>
  );
}

// -------------------------------------------------------------- the wallet

const PIDGE_LOW_BALANCE_PAISE = 10_000;

function WalletSection({
  partner,
  onChange,
}: {
  partner: DeliveryPartnerAccount;
  onChange: (next: DeliverySettings) => void;
}) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const exhausted = partner.funds_exhausted_at !== null;
  const low =
    partner.balance_paise !== null &&
    partner.balance_paise < PIDGE_LOW_BALANCE_PAISE;
  const warned = partner.funds_warned_at !== null;

  async function iToppedUp() {
    setBusy(true);
    setError(null);
    try {
      onChange(await probeDeliveryPartner());
    } catch (err) {
      setError(errorMessage(err, "Pidge still would not confirm the account."));
    } finally {
      setBusy(false);
    }
  }

  return (
    <div
      className={`mt-6 rounded-lg border p-4 ${
        exhausted || low
          ? "border-red-500/40 bg-red-500/5"
          : "border-black/10 dark:border-white/10"
      }`}
    >
      <h3 className="text-sm font-semibold uppercase tracking-wide text-neutral-500">
        Pidge wallet
      </h3>

      <p className="mt-2 text-sm text-neutral-600 dark:text-neutral-400">
        {partner.balance_paise !== null ? (
          <>
            Balance:{" "}
            <span className="font-medium tabular-nums">
              ₹{(partner.balance_paise / 100).toLocaleString("en-IN")}
            </span>
          </>
        ) : (
          "Your balance lives on Pidge — this page can't read it directly."
        )}
      </p>

      {(exhausted || low) && (
        <p className="mt-3 rounded-lg border border-red-500/40 bg-red-500/10 px-3 py-2 text-sm text-red-800 dark:text-red-300">
          {exhausted
            ? "Pidge refused a booking because this account's wallet is empty. Orders will hold until it's topped up."
            : "This Pidge wallet is below ₹100. Top it up before the next delivery fails."}
          {warned
            ? " A refill email has been sent to the kitchen support email."
            : ""}
        </p>
      )}

      <div className="mt-4 flex flex-wrap gap-2">
        {partner.topup_url && (
          <a
            href={partner.topup_url}
            target="_blank"
            rel="noopener noreferrer"
            className="rounded-lg border border-black/15 px-3 py-1.5 text-sm transition hover:bg-black/5 dark:border-white/15 dark:hover:bg-white/5"
          >
            Top up on Pidge
          </a>
        )}
        {exhausted && (
          <button
            onClick={iToppedUp}
            disabled={busy}
            className="rounded-lg bg-neutral-900 px-3 py-1.5 text-sm text-white transition hover:bg-neutral-700 disabled:cursor-not-allowed disabled:opacity-50 dark:bg-white dark:text-neutral-900 dark:hover:bg-neutral-200"
          >
            {busy ? "Checking…" : "I've topped up"}
          </button>
        )}
      </div>

      {error && (
        <p role="alert" className="mt-3 text-sm text-red-700 dark:text-red-300">
          {error}
        </p>
      )}
    </div>
  );
}
