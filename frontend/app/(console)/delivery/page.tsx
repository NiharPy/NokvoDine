"use client";

import Link from "next/link";
import { useEffect, useState } from "react";

import { PageHeader } from "@/components/PageHeader";
import { paiseToRupeeInput, parseRupeesToPaise } from "@/lib/money";
import {
  ApiError,
  SELF_DELIVERY_FEE_CAP_PAISE,
  addRider,
  connectDeliveryPartner,
  disconnectDeliveryPartner,
  getDeliverySettings,
  listRiders,
  removeRider,
  updateRider,
  probeDeliveryPartner,
  regenerateDeliveryCallback,
  setDeliveryMode,
  setDeliveryPartnerEnabled,
  type DeliveryPartnerAccount,
  type DeliverySettings,
  type Rider,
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
 * ⚠️ THE PASSWORD IS NEVER READ BACK. `DeliverySettings.partner` carries its
 * last four characters and nothing else — see `lib/api.ts`'s comment on
 * `DeliveryPartnerAccount`. Pidge exchanges the username and password at
 * `/login` for a token the server caches; neither the password nor that token
 * is anything this page knows about.
 *
 * ⚠️ THIS ASKED FOR A SINGLE API KEY UNTIL 2026-09-15, on the belief that one
 * authenticates every call on its own. That was never measured against Pidge,
 * and the STAFF connect form never changed — so the two paths disagreed and
 * this one posted a body the API refused.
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

/** The address a rider is sent to, or null when there is not one yet.
 *
 * Coordinates alone are NOT enough: a courier's create-order refuses to book
 * without the city and pincode, so a restaurant whose location predates those
 * columns reads as unset here and is sent back to the picker. */
function pickupLabel(settings: DeliverySettings): string | null {
  if (!settings.city || settings.latitude === null) return null;
  const parts = [settings.pickup_address, settings.city, settings.postal_code];
  return parts.filter(Boolean).join(", ");
}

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
          {/* ⚠️ ABOVE the Pidge card, and only while in-house delivery is on.
              A roster is meaningless to a restaurant Pidge delivers for, and
              putting it under a card headed "Delivery partner" — a different
              noun for a different thing — is how the wrong one gets edited. */}
          {settings.self_delivery && <RidersCard />}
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
        <ConnectForm
          onConnected={onChange}
          topupUrl={settings.topup_url}
          pickup={pickupLabel(settings)}
        />
      ) : (
        <>
          <div className="mt-3 flex flex-wrap items-center gap-3">
            <span className="text-base font-medium">Pidge</span>
            <span className="rounded-full bg-neutral-100 px-2.5 py-0.5 text-xs text-neutral-600 dark:bg-neutral-800 dark:text-neutral-400">
              {partner.credential_masked}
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

          <CallbackUrl partner={partner} busy={busy} run={run} />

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

          {partner && (
            <WalletSection
              partner={partner}
              topupUrl={settings.topup_url}
              onChange={onChange}
            />
          )}
        </>
      )}
    </section>
  );
}

/** Where Pidge should POST this restaurant's status updates.
 *
 * ⚠️ ONE URL PER RESTAURANT, AND THAT IS THE WHOLE REASON THIS EXISTS. The
 * platform has a single courier-callback secret, which is the right shape for
 * Uber — our account, registered once by us — and the wrong shape for a
 * provider whose account belongs to the restaurant. Showing a restaurant the
 * platform token would hand every tenant a key that pushes a status onto any
 * other tenant's delivery, so this one names their account alone.
 *
 * ⚠️ THE URL IS A SECRET AND IS NOT RENDERED IN FULL. Copy puts it on the
 * clipboard without it ever being on screen to be photographed or shared — the
 * same reason the stored credential is shown as `••••4f2a` rather than in full.
 */
function CallbackUrl({
  partner,
  busy,
  run,
}: {
  partner: DeliveryPartnerAccount;
  busy: boolean;
  run: (action: () => Promise<DeliverySettings>) => void;
}) {
  const [copied, setCopied] = useState(false);
  const [confirming, setConfirming] = useState(false);
  const url = partner.callback_url;

  return (
    <div className="mt-4 rounded-lg border border-black/10 bg-black/[0.02] px-3 py-3 dark:border-white/10 dark:bg-white/[0.03]">
      <p className="text-sm font-medium">Status updates from Pidge</p>
      <p className="mt-1 text-sm text-neutral-600 dark:text-neutral-400">
        {url
          ? "Give this address to Pidge and ask them to send order status updates to it. Until they do, we find out by asking them on a timer instead — your diners see the rider later than they could."
          : "Generate an address to give Pidge, so order updates reach your diners as they happen rather than on our next check."}
      </p>

      {url ? (
        <>
          <p className="mt-2 font-mono text-xs text-neutral-500">
            {`${url.slice(0, url.lastIndexOf("/") + 1)}••••${url.slice(-4)}`}
          </p>
          <div className="mt-2 flex flex-wrap gap-2">
            <button
              onClick={() => {
                void navigator.clipboard?.writeText(url);
                setCopied(true);
              }}
              className="rounded-lg border border-black/15 px-3 py-1.5 text-sm transition hover:bg-black/5 dark:border-white/15 dark:hover:bg-white/5"
            >
              {copied ? "Copied" : "Copy address"}
            </button>
            {confirming ? (
              <>
                <button
                  onClick={() => {
                    setConfirming(false);
                    setCopied(false);
                    run(regenerateDeliveryCallback);
                  }}
                  disabled={busy}
                  className="rounded-lg px-3 py-1.5 text-sm text-red-600 transition hover:bg-red-500/10 disabled:opacity-50"
                >
                  Replace it — updates stop until Pidge has the new one
                </button>
                <button
                  onClick={() => setConfirming(false)}
                  className="rounded-lg px-3 py-1.5 text-sm text-neutral-500 transition hover:bg-black/5 dark:hover:bg-white/5"
                >
                  Keep it
                </button>
              </>
            ) : (
              <button
                onClick={() => setConfirming(true)}
                disabled={busy}
                className="rounded-lg px-3 py-1.5 text-sm text-neutral-500 transition hover:bg-black/5 disabled:opacity-50 dark:hover:bg-white/5"
              >
                Replace
              </button>
            )}
          </div>
        </>
      ) : (
        <button
          onClick={() => run(regenerateDeliveryCallback)}
          disabled={busy}
          className="mt-2 rounded-lg border border-black/15 px-3 py-1.5 text-sm transition hover:bg-black/5 disabled:opacity-50 dark:border-white/15 dark:hover:bg-white/5"
        >
          Generate address
        </button>
      )}
    </div>
  );
}

function ConnectForm({
  onConnected,
  topupUrl,
  pickup,
}: {
  onConnected: (next: DeliverySettings) => void;
  topupUrl: string | null;
  /** The restaurant's own address, or null when it has not set one. */
  pickup: string | null;
}) {
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  // Both halves: a key to send, and somewhere for a rider to collect from.
  // The server enforces the second too — this only avoids offering a button
  // whose only possible outcome is a 400.
  const valid =
    username.trim() !== "" && password.trim() !== "" && pickup !== null;

  async function connect() {
    if (!valid || busy) return;
    setBusy(true);
    setError(null);
    try {
      const next = await connectDeliveryPartner({
        username: username.trim(),
        password: password.trim(),
      });
      onConnected(next);
      // Cleared on success only, and only the secret. A rejected password
      // stays in the box — retyping it because the first attempt failed is a
      // punishment for the wrong mistake — and the username stays either way,
      // since it is almost never the half that was wrong.
      setPassword("");
    } catch (err) {
      setError(
        errorMessage(err, "Pidge would not accept that username and password."),
      );
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="mt-3">
      <p className="max-w-prose text-sm text-neutral-600 dark:text-neutral-400">
        Connect your own Pidge business account with its API key. We send it to
        Pidge once to prove it works before storing anything — NOKVO keeps it
        encrypted and never shows it again.
      </p>

      <div className="mt-4 grid max-w-md gap-3 sm:grid-cols-2">
        <label className="text-sm">
          <span className="text-neutral-600 dark:text-neutral-400">
            Pidge username
          </span>
          <input
            type="text"
            value={username}
            onChange={(event) => setUsername(event.target.value)}
            autoComplete="off"
            spellCheck={false}
            placeholder="The login you use on Pidge"
            className="mt-1 w-full rounded-lg border border-black/15 bg-white px-3 py-2 text-sm dark:border-white/15 dark:bg-neutral-900"
          />
        </label>
        <label className="text-sm">
          <span className="text-neutral-600 dark:text-neutral-400">
            Pidge password
          </span>
          <input
            // ⚠️ A REAL PASSWORD THIS TIME. Pidge exchanges the pair at
            // `/login` for a token; nothing is stored that can be read back.
            type="password"
            value={password}
            onChange={(event) => setPassword(event.target.value)}
            autoComplete="off"
            spellCheck={false}
            placeholder="Your Pidge password"
            className="mt-1 w-full rounded-lg border border-black/15 bg-white px-3 py-2 text-sm dark:border-white/15 dark:bg-neutral-900"
          />
          {topupUrl && (
            <a
              href={topupUrl}
              target="_blank"
              rel="noopener noreferrer"
              className="mt-1.5 inline-block text-xs text-neutral-500 underline underline-offset-2 hover:text-neutral-800 dark:hover:text-neutral-200"
            >
              Open your Pidge dashboard →
            </a>
          )}
        </label>
        {/* ⚠️ WHERE YOU DELIVER FROM IS NOT ASKED FOR HERE ANY MORE.
            This was a place picker plus city, state, pincode and radius — all
            of which the settings page already collects. Two records of one
            fact, and the address a rider is actually sent to was whichever got
            typed second. The server builds Pidge's coverage from the
            restaurant row and refuses to connect without one. */}
        <div className="text-sm sm:col-span-2">
          <span className="text-neutral-600 dark:text-neutral-400">
            Where riders collect from
          </span>
          {pickup ? (
            <p className="mt-1 rounded-lg border border-black/10 bg-neutral-50 px-3 py-2 text-sm dark:border-white/10 dark:bg-neutral-800/50">
              {pickup}
            </p>
          ) : (
            <p className="mt-1 rounded-lg border border-amber-500/40 bg-amber-500/10 px-3 py-2 text-sm text-amber-800 dark:text-amber-200">
              Not set yet. Pidge needs a pickup point before it can quote or
              book —{" "}
              <Link href="/settings" className="underline underline-offset-2">
                set your location in Settings
              </Link>{" "}
              first.
            </p>
          )}
        </div>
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
  topupUrl,
  onChange,
}: {
  partner: DeliveryPartnerAccount;
  topupUrl: string | null;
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
        {topupUrl && (
          <a
            href={topupUrl}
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


// ---------------------------------------------------------------- your riders

/**
 * The restaurant's own riders — added here, by them, and nowhere else.
 *
 * ⚠️ THIS IS NOT THE "DELIVERY PARTNER" CARD BELOW IT. That one is a Pidge
 * LOGIN with a wallet attached; these are people. The API says `riders` for
 * the same reason this component does, even though the table is still
 * `delivery_partners` — see `app/schemas/rider.py`.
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
