"use client";

import { useCallback, useEffect, useState } from "react";

import {
  ApiError,
  LOW_BALANCE_PAISE,
  adjustWallet,
  openWallet,
  type Wallet,
  type WalletEntry,
} from "@/lib/api";

/**
 * The delivery wallet, on the admin restaurant page.
 *
 * WHY IT SITS BESIDE THE SELF-DELIVERY SWITCH. The two are one decision seen
 * from opposite sides: a restaurant either carries its own orders or prepays
 * NOKVO's delivery partners to. Reading them apart is how somebody concludes a
 * kitchen has no delivery at all.
 *
 * ⚠️ NO WALLET IS NOT A ZERO BALANCE, and this card says so in words rather
 * than drawing ₹0. A restaurant that was never put on the prepaid model
 * dispatches exactly as it always has; showing it an empty wallet would claim
 * it had run out of something it never had, and would make the "open a wallet"
 * action look like a top-up.
 *
 * ⚠️ OPENING A WALLET IS A BILLING DECISION, not a convenience. From that
 * moment the restaurant must keep it funded to dispatch and cannot switch to
 * its own rider until the balance is spent — so the button says what it does
 * and the consequences are written next to it, not in a tooltip.
 *
 * ⚠️ STAFF CANNOT TOP UP HERE. Money arrives through Razorpay's webhook, which
 * is the only thing that can prove it did. What staff have is an ADJUSTMENT,
 * which is a different sentence and is audited as one.
 */

function rupees(paise: number): string {
  const sign = paise < 0 ? "-" : "";
  return `${sign}₹${(Math.abs(paise) / 100).toLocaleString("en-IN", {
    minimumFractionDigits: 0,
    maximumFractionDigits: 2,
  })}`;
}

const KIND_LABEL: Record<WalletEntry["kind"], string> = {
  topup: "Top-up",
  debit: "Delivery",
  refund: "Refund",
  adjustment: "Adjustment",
};

export default function WalletCard({
  restaurantId,
  wallet,
  onChange,
}: {
  restaurantId: number;
  wallet: Wallet | null;
  onChange: (next: Wallet) => void;
}) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [adjusting, setAdjusting] = useState(false);
  const [amount, setAmount] = useState("");
  const [note, setNote] = useState("");

  async function run(action: () => Promise<Wallet>) {
    setBusy(true);
    setError(null);
    try {
      onChange(await action());
      setAdjusting(false);
      setAmount("");
      setNote("");
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Could not save that.");
    } finally {
      setBusy(false);
    }
  }

  // Rupees in, paise out, and a leading minus is a real answer — an adjustment
  // is the one movement allowed to point either way.
  const parsed = amount.trim() === "" ? NaN : Number(amount);
  const paise = Number.isFinite(parsed) ? Math.round(parsed * 100) : NaN;
  const canAdjust =
    Number.isFinite(paise) && paise !== 0 && note.trim().length > 0 && !busy;

  if (wallet === null) {
    return (
      <section className="mt-6 rounded-xl border border-black/10 bg-white p-5 dark:border-white/10 dark:bg-neutral-900">
        <h2 className="text-sm font-semibold uppercase tracking-wide text-neutral-500">
          Delivery wallet
        </h2>
        <p className="mt-2 max-w-prose text-sm text-neutral-600 dark:text-neutral-400">
          This restaurant is <strong>not on prepaid delivery</strong>. Couriers
          are booked without a balance, exactly as before.
        </p>
        <p className="mt-2 max-w-prose text-sm text-neutral-600 dark:text-neutral-400">
          Opening a wallet changes how they operate: they must keep it funded to
          dispatch, and cannot switch to their own rider until the balance is
          spent.
        </p>
        <button
          onClick={() => void run(() => openWallet(restaurantId))}
          disabled={busy}
          className="mt-4 rounded-lg bg-neutral-900 px-4 py-2 text-sm text-white transition hover:bg-neutral-700 disabled:opacity-50 dark:bg-white dark:text-neutral-900 dark:hover:bg-neutral-200"
        >
          {busy ? "Opening…" : "Put on prepaid delivery"}
        </button>
        {error && (
          <p role="alert" className="mt-3 text-sm text-red-700 dark:text-red-300">
            {error}
          </p>
        )}
      </section>
    );
  }

  const overdrawn = wallet.balance_paise < 0;

  return (
    <section
      className={`mt-6 rounded-xl border p-5 transition ${
        overdrawn
          ? "border-red-500/40 bg-red-500/5"
          : wallet.low
            ? "border-amber-500/40 bg-amber-500/5"
            : "border-black/10 bg-white dark:border-white/10 dark:bg-neutral-900"
      }`}
    >
      <div className="flex flex-wrap items-start justify-between gap-4">
        <div>
          <h2 className="text-sm font-semibold uppercase tracking-wide text-neutral-500">
            Delivery wallet
          </h2>
          <p className="mt-2 text-3xl font-semibold tabular-nums">
            {rupees(wallet.balance_paise)}
          </p>
          <p className="mt-1 max-w-prose text-sm text-neutral-600 dark:text-neutral-400">
            {overdrawn ? (
              <>
                Overdrawn. A courier charged more than it quoted on the last
                delivery, so this went below zero — nothing further will be
                dispatched until it is topped up.
              </>
            ) : wallet.low ? (
              <>
                Running low. Below {rupees(LOW_BALANCE_PAISE)}, and dispatch
                stops when it reaches zero.
              </>
            ) : (
              <>Prepaid for NOKVO&rsquo;s delivery partners. Every booking is
              debited at what the courier actually charged.</>
            )}
          </p>
        </div>

        <button
          onClick={() => setAdjusting((open) => !open)}
          className="shrink-0 rounded-lg border border-black/15 px-3 py-1.5 text-sm transition hover:bg-black/5 dark:border-white/15 dark:hover:bg-white/5"
        >
          {adjusting ? "Cancel" : "Adjust"}
        </button>
      </div>

      {adjusting && (
        <div className="mt-4 rounded-lg border border-black/10 p-4 dark:border-white/10">
          <p className="text-sm font-medium">Adjust the balance</p>
          <p className="mt-1 max-w-prose text-sm text-neutral-600 dark:text-neutral-400">
            Not a top-up — restaurants pay through Razorpay, and that is the
            only thing that can prove money arrived. This is for a refund agreed
            off-platform, goodwill after a courier failure, or correcting an
            entry that was wrong. Negative takes money out.
          </p>

          <div className="mt-3 flex flex-wrap items-end gap-2">
            <label className="flex flex-col gap-1">
              <span className="text-xs text-neutral-500">Amount (₹)</span>
              <input
                value={amount}
                onChange={(event) => setAmount(event.target.value)}
                inputMode="text"
                placeholder="-250"
                className="w-32 rounded-lg border border-black/15 bg-white px-3 py-2 text-sm tabular-nums dark:border-white/15 dark:bg-neutral-900"
              />
            </label>
            <label className="flex min-w-48 flex-1 flex-col gap-1">
              <span className="text-xs text-neutral-500">Reason (required)</span>
              <input
                value={note}
                onChange={(event) => setNote(event.target.value)}
                placeholder="Refund: courier never collected ND4K2P9"
                className="rounded-lg border border-black/15 bg-white px-3 py-2 text-sm dark:border-white/15 dark:bg-neutral-900"
              />
            </label>
            <button
              onClick={() =>
                void run(() =>
                  adjustWallet(restaurantId, {
                    amount_paise: paise,
                    note: note.trim(),
                  }),
                )
              }
              disabled={!canAdjust}
              className="rounded-lg bg-neutral-900 px-4 py-2 text-sm text-white transition hover:bg-neutral-700 disabled:cursor-not-allowed disabled:opacity-50 dark:bg-white dark:text-neutral-900"
            >
              {busy ? "Saving…" : "Apply"}
            </button>
          </div>
        </div>
      )}

      {wallet.entries.length > 0 && (
        <ul className="mt-5 divide-y divide-black/5 border-t border-black/5 pt-1 text-sm dark:divide-white/5 dark:border-white/5">
          {wallet.entries.map((entry) => (
            <li
              key={entry.id}
              className="flex flex-wrap items-baseline justify-between gap-3 py-2"
            >
              <span className="min-w-0">
                <span className="font-medium">{KIND_LABEL[entry.kind]}</span>
                {entry.note && (
                  <span className="text-neutral-500"> · {entry.note}</span>
                )}
              </span>
              <span className="flex shrink-0 items-baseline gap-4 tabular-nums">
                <span
                  className={
                    entry.amount_paise < 0
                      ? "text-neutral-500"
                      : "text-emerald-700 dark:text-emerald-400"
                  }
                >
                  {entry.amount_paise > 0 ? "+" : ""}
                  {rupees(entry.amount_paise)}
                </span>
                <span className="w-20 text-right text-neutral-500">
                  {rupees(entry.balance_after_paise)}
                </span>
              </span>
            </li>
          ))}
        </ul>
      )}

      {error && (
        <p role="alert" className="mt-3 text-sm text-red-700 dark:text-red-300">
          {error}
        </p>
      )}
    </section>
  );
}
