/**
 * Money formatting.
 *
 * Mirrors `rupees()` in agent.py, so the console and WhatsApp render a bill
 * identically. Amounts are integer **paise** everywhere in state and on the
 * wire — this is the only place they become a string, and nothing here ever
 * feeds back into a calculation.
 */

/** 45075 → "₹450.75", 45000 → "₹450" */
export function formatPaise(paise: number): string {
  const negative = paise < 0;
  const abs = Math.abs(Math.trunc(paise));
  const whole = Math.floor(abs / 100);
  const frac = abs % 100;

  const grouped = whole.toLocaleString("en-IN");
  const body = frac === 0 ? `₹${grouped}` : `₹${grouped}.${String(frac).padStart(2, "0")}`;

  return negative ? `-${body}` : body;
}

/**
 * Parse a rupee string from an input into integer paise.
 *
 * Rounds rather than truncates, so "450.999" becomes ₹451.00 and not ₹450.99.
 * Returns null on anything unparseable, so callers must handle bad input
 * instead of silently storing NaN.
 */
export function parseRupeesToPaise(input: string): number | null {
  const trimmed = input.trim().replace(/[₹,\s]/g, "");
  if (!trimmed || !/^\d*\.?\d*$/.test(trimmed)) return null;

  const value = Number(trimmed);
  if (!Number.isFinite(value) || value < 0) return null;

  return Math.round(value * 100);
}

/** Inverse of the above, for pre-filling an edit field. */
export function paiseToRupeeInput(paise: number): string {
  return (paise / 100).toFixed(2);
}

/** "3h ago" / "12m ago" — relative age of an order. */
export function timeAgo(iso: string): string {
  const seconds = Math.floor((Date.now() - new Date(iso).getTime()) / 1000);
  if (seconds < 60) return "just now";
  const minutes = Math.floor(seconds / 60);
  if (minutes < 60) return `${minutes}m ago`;
  const hours = Math.floor(minutes / 60);
  if (hours < 24) return `${hours}h ago`;
  return `${Math.floor(hours / 24)}d ago`;
}
