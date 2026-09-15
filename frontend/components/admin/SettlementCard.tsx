"use client";

import { useState } from "react";
import { ApiError, type SettlementInput, type SettlementSettings } from "@/lib/api";
import { EMPTY_BANK, normalizeBank, validateBank } from "@/lib/bank";
import BankFields from "./BankFields";

export default function SettlementCard({ restaurant, onSave }: {
  restaurant: SettlementSettings;
  onSave: (input: SettlementInput) => Promise<SettlementSettings>;
}) {
  const [bank, setBank] = useState({ ...EMPTY_BANK });
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState<string | null>(null);
  const registered = Boolean(restaurant.cashfree_vendor_id);
  const stored = Boolean(restaurant.bank_ifsc && restaurant.bank_account_holder);

  async function save(event: React.FormEvent) {
    event.preventDefault();
    const problem = validateBank(bank);
    if (problem) { setMessage(problem); return; }
    setBusy(true);
    setMessage(null);
    try {
      const updated = await onSave(
        bank.bank_account_number.trim() ? normalizeBank(bank) : {});
      setBank({ ...EMPTY_BANK });
      setMessage(updated.cashfree_vendor_id
        ? "Account registered. Cashfree checks its verification status before each payment."
        : "Details saved. Registration is pending; try again when Cashfree is available.");
    } catch (err) {
      setMessage(err instanceof ApiError ? err.message : "Could not save the settlement account.");
    } finally { setBusy(false); }
  }

  return <section className="rounded-xl border border-black/10 p-5 dark:border-white/10">
    <h2 className="font-semibold">Food payment settlements</h2>
    {stored && <p className="mt-2 text-sm text-neutral-500">
      {restaurant.bank_account_holder} · {restaurant.bank_ifsc}
    </p>}
    {registered ? <p className="mt-2 text-sm text-neutral-500">
      Registered with Cashfree. Registration alone does not mean bank verification
      is complete; it is checked before a diner pays. Contact support to change
      this account and verify the replacement.
    </p> : <form onSubmit={save} className="mt-4 space-y-4">
      <div className="grid gap-4 sm:grid-cols-2">
        <BankFields bank={bank} set={(key, value) => setBank(previous => ({ ...previous, [key]: value }))} />
      </div>
      <button disabled={busy || (!stored && !bank.bank_account_number.trim())}
        className="rounded-lg bg-neutral-900 px-4 py-2 text-sm text-white disabled:opacity-50 dark:bg-white dark:text-neutral-900">
        {busy ? "Registering…" : stored && !bank.bank_account_number.trim() ? "Retry saved account registration" : "Save and register account"}
      </button>
    </form>}
    {message && <p role="status" className="mt-3 text-sm">{message}</p>}
  </section>;
}
