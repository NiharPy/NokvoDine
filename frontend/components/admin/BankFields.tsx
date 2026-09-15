"use client";

import type { BankDetails } from "@/lib/bank";
import { Text } from "./onboarding/fields";

export default function BankFields({ bank, set }: {
  bank: BankDetails;
  set: (key: keyof BankDetails, value: string) => void;
}) {
  return <>
    <div className="sm:col-span-2">
      <h3 className="text-sm font-semibold">Settlement bank account</h3>
      <p className="mt-1 text-sm text-neutral-500">
        Food payments go to this account through Cashfree. Enter all three
        details to register it, or add them later in Settings.
        Bank verification must finish before diners can pay online.
      </p>
    </div>
    <Text label="Account holder name" value={bank.bank_account_holder}
      onChange={value => set("bank_account_holder", value)} wide
      hint="Exactly as shown on the bank account." />
    <Text label="Account number" value={bank.bank_account_number}
      onChange={value => set("bank_account_number", value)} numeric mono
      hint="Keep leading zeros. This number is not saved in the browser draft." />
    <Text label="IFSC" value={bank.bank_ifsc}
      onChange={value => set("bank_ifsc", value)} mono upper
      placeholder="YESB0000262" />
  </>;
}
