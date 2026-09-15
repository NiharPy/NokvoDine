export type BankDetails = {
  bank_account_number: string;
  bank_ifsc: string;
  bank_account_holder: string;
};

export const EMPTY_BANK: BankDetails = {
  bank_account_number: "", bank_ifsc: "", bank_account_holder: "",
};

export function normalizeBank(bank: BankDetails): BankDetails {
  return {
    bank_account_number: bank.bank_account_number.replace(/[\s-]/g, ""),
    bank_ifsc: bank.bank_ifsc.replace(/\s/g, "").toUpperCase(),
    bank_account_holder: bank.bank_account_holder.trim().replace(/\s+/g, " "),
  };
}

/** Early form feedback only. The API validates again and Cashfree verifies. */
export function validateBank(value: BankDetails): string | null {
  const bank = normalizeBank(value);
  const count = Object.values(bank).filter(Boolean).length;
  if (!count) return null;
  if (count !== 3) return "Enter the account number, IFSC and account holder together.";
  if (!/^[0-9]{9,18}$/.test(bank.bank_account_number)) {
    return "The account number must contain 9–18 digits. Keep any leading zeros.";
  }
  if (!/^[A-Z]{4}0[A-Z0-9]{6}$/.test(bank.bank_ifsc)) {
    return "An IFSC is four letters, a zero, then six letters or digits.";
  }
  if (bank.bank_account_holder.length > 100) return "The account holder name must be at most 100 characters.";
  return null;
}
