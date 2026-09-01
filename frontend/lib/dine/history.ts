"use client";

/**
 * Client for `/api/history/<token>` — a diner's own orders and their documents.
 *
 * Public and unauthenticated, and it sends no credentials for the reason
 * `places.ts` states: attaching a session cookie to a request that ignores it
 * only widens what a CORS mistake could expose. The token in the path is the
 * whole credential, and it arrived in a WhatsApp message.
 */

const API = process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000";

export type HistoryLine = {
  name: string;
  qty: number;
  line_paise: number;
};

export type HistoryOrder = {
  code: string;
  placed_at: string;
  status: string;
  restaurant_name: string;
  restaurant_slug: string;
  subtotal_paise: number;
  tax_paise: number;
  delivery_paise: number;
  total_paise: number;
  lines: HistoryLine[];
  /**
   * ⚠️ NULL IS MEANINGFUL, NOT MISSING DATA. A number means a real tax invoice
   * exists. Null means the restaurant was not GST-registered when the order
   * completed, or the order predates invoicing — either way the document is an
   * order receipt and the UI must not call it an invoice.
   */
  invoice_number: string | null;
};

export type DocumentLine = {
  description: string;
  hsn_sac: string;
  qty: number;
  unit_paise: number;
  line_paise: number;
};

export type TaxDocument = {
  /** Which document this is. The heading reads from this and nothing else. */
  is_tax_invoice: boolean;
  number: string | null;
  issued_at: string | null;
  supplied_at: string;
  order_code: string;

  supplier_legal_name: string;
  supplier_trade_name: string;
  supplier_address: string | null;
  supplier_gstin: string | null;
  supplier_state_code: string | null;

  recipient_name: string | null;
  recipient_address: string | null;

  lines: DocumentLine[];
  taxable_paise: number;
  /** The total tax charged. On an invoice it equals cgst + sgst exactly. */
  tax_paise: number;
  cgst_paise: number;
  sgst_paise: number;
  delivery_paise: number;
  total_paise: number;
  tax_rate_percent: number;
};

/**
 * ⚠️ EVERY FAILURE IS THE SAME FAILURE, matching the server. Expired, forged
 * and never-existed all arrive as 404, and the page says the one thing that
 * always works: ask the bot for a fresh link.
 */
export class LinkExpired extends Error {}

async function get<T>(path: string, signal?: AbortSignal): Promise<T> {
  const response = await fetch(`${API}${path}`, {
    signal,
    headers: { Accept: "application/json" },
  });
  if (response.status === 404) throw new LinkExpired();
  if (!response.ok) throw new Error(`history ${response.status}`);
  return (await response.json()) as T;
}

export const fetchHistory = (token: string, signal?: AbortSignal) =>
  get<{ orders: HistoryOrder[] }>(
    `/api/history/${encodeURIComponent(token)}`,
    signal,
  );

export const fetchDocument = (
  token: string,
  code: string,
  signal?: AbortSignal,
) =>
  get<TaxDocument>(
    `/api/history/${encodeURIComponent(token)}/document/${encodeURIComponent(code)}`,
    signal,
  );

/** "1 September 2026". Documents get a spelled month; a bill is not a log. */
export function longDate(iso: string): string {
  return new Date(iso).toLocaleDateString("en-IN", {
    day: "numeric",
    month: "long",
    year: "numeric",
  });
}

export function shortDate(iso: string): string {
  return new Date(iso).toLocaleDateString("en-IN", {
    day: "numeric",
    month: "short",
    year: "numeric",
  });
}
