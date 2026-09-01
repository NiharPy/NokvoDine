"use client";

import Link from "next/link";
import { use, useEffect, useState } from "react";

import {
  fetchDocument,
  LinkExpired,
  longDate,
  type TaxDocument,
} from "@/lib/dine/history";
import { formatPaise } from "@/lib/money";

/**
 * One order's tax invoice — or its receipt.
 *
 * ⚠️ TWO DOCUMENTS, ONE PAGE, AND `is_tax_invoice` DECIDES. A tax invoice may
 * only be issued by a GST-registered supplier and must carry their GSTIN,
 * legal name and registered address. When the server did not issue one, this
 * renders an ORDER RECEIPT: same figures, no tax-document claim, no GSTIN row,
 * no HSN/SAC column, and a line saying plainly what it is.
 *
 * Rendering a receipt under an invoice's heading would be a false document,
 * which is why the flag drives the heading, the columns and the footnote from
 * one place rather than three.
 *
 * ⚠️ `window.print()` IS THE DOWNLOAD, and there is no PDF library anywhere in
 * this stack. Both mobile platforms offer "Save as PDF" from the system print
 * sheet, so the browser produces a better document than a server-side renderer
 * would — with none of the fonts, layout engine or attack surface a renderer
 * would add for one page. `@media print` does the work.
 */
export default function DocumentPage({
  params,
}: {
  params: Promise<{ token: string; code: string }>;
}) {
  const { token, code } = use(params);
  const [doc, setDoc] = useState<TaxDocument | null>(null);
  const [expired, setExpired] = useState(false);

  useEffect(() => {
    const controller = new AbortController();
    fetchDocument(token, code, controller.signal)
      .then(setDoc)
      .catch((error) => {
        if (error instanceof DOMException && error.name === "AbortError") return;
        setExpired(true);
      });
    return () => controller.abort();
  }, [token, code]);

  if (expired) {
    return (
      <main className="mx-auto w-full max-w-[36rem] px-5 py-10">
        <h1 className="dine-display text-[28px] text-dine-ink">
          We can&rsquo;t open that
        </h1>
        <p className="mt-3 text-[15px] leading-relaxed text-dine-ink-2">
          The link may have expired. Message NOKVO Dine on WhatsApp and tap{" "}
          <strong className="font-semibold text-dine-ink">My orders</strong> for
          a fresh one.
        </p>
      </main>
    );
  }

  if (!doc) {
    return (
      <main className="mx-auto w-full max-w-[36rem] px-5 py-10">
        <p className="text-[15px] text-dine-ink-3">Loading…</p>
      </main>
    );
  }

  const title = doc.is_tax_invoice ? "Tax Invoice" : "Order Receipt";

  return (
    <main className="mx-auto w-full max-w-[46rem] px-5 py-8 print:max-w-none print:px-0 print:py-0">
      {/* Everything in this bar is navigation, and navigation has no place on
          a printed document. */}
      <div className="mb-6 flex items-center gap-3 print:hidden">
        <Link
          href={`/h/${token}`}
          className="dine-focus rounded-dine-pill text-[13.5px] text-dine-ink-2 underline underline-offset-4 hover:text-dine-ink"
        >
          ← All orders
        </Link>
        <button
          type="button"
          onClick={() => window.print()}
          className="dine-focus ml-auto rounded-dine-pill bg-dine-brand px-4 py-2 text-[14px] font-semibold text-dine-brand-ink shadow-[var(--dine-shadow-brand)] transition-opacity hover:opacity-90"
        >
          Download {doc.is_tax_invoice ? "invoice" : "receipt"}
        </button>
      </div>

      <article className="dine-document rounded-dine-card border border-dine-line bg-dine-panel p-6 sm:p-8 print:rounded-none print:border-0 print:p-0">
        <header className="flex flex-wrap items-start justify-between gap-4 border-b border-dine-line pb-5">
          <div>
            <h1 className="dine-display text-[26px] leading-none text-dine-ink">
              {title}
            </h1>
            {doc.number && (
              <p className="mt-1.5 font-mono text-[13px] text-dine-ink-2">
                No. {doc.number}
              </p>
            )}
          </div>
          <dl className="text-right text-[12.5px] leading-relaxed text-dine-ink-2">
            <div>
              <dt className="inline text-dine-ink-3">
                Order{" "}
              </dt>
              <dd className="inline font-mono">{doc.order_code}</dd>
            </div>
            <div>
              <dt className="inline text-dine-ink-3">
                Supplied{" "}
              </dt>
              <dd className="inline tabular-nums">
                {longDate(doc.supplied_at)}
              </dd>
            </div>
            {doc.issued_at && (
              <div>
                <dt className="inline text-dine-ink-3">
                  Issued{" "}
                </dt>
                <dd className="inline tabular-nums">
                  {longDate(doc.issued_at)}
                </dd>
              </div>
            )}
          </dl>
        </header>

        <section className="grid gap-6 border-b border-dine-line py-5 sm:grid-cols-2">
          <Party label="Supplied by">
            <p className="font-semibold text-dine-ink">
              {doc.supplier_legal_name}
            </p>
            {doc.supplier_trade_name !== doc.supplier_legal_name && (
              // ⚠️ THE TRADING NAME IS NOT THE LEGAL NAME, and a diner knows
              // the restaurant by the first. Both are shown so the document is
              // recognisable AND correct.
              <p className="text-dine-ink-2">
                trading as {doc.supplier_trade_name}
              </p>
            )}
            {doc.supplier_address && <p>{doc.supplier_address}</p>}
            {doc.supplier_gstin && (
              <p className="mt-1 font-mono text-[12px]">
                GSTIN {doc.supplier_gstin}
              </p>
            )}
          </Party>

          <Party label="Supplied to">
            <p className="font-semibold text-dine-ink">
              {doc.recipient_name || "Customer"}
            </p>
            {doc.recipient_address && <p>{doc.recipient_address}</p>}
          </Party>
        </section>

        <div className="overflow-x-auto py-5">
          <table className="w-full text-left text-[13px]">
            <thead>
              <tr className="text-[11px] uppercase tracking-[0.07em] text-dine-ink-3">
                <th className="pb-2 font-semibold">Description</th>
                {/* No HSN/SAC column on a receipt: those are tax-invoice
                    fields, and printing one on a document that is not a tax
                    invoice is the same false claim in smaller type. */}
                {doc.is_tax_invoice && (
                  <th className="pb-2 font-semibold">HSN/SAC</th>
                )}
                <th className="pb-2 text-right font-semibold">Qty</th>
                <th className="pb-2 text-right font-semibold">Rate</th>
                <th className="pb-2 text-right font-semibold">Amount</th>
              </tr>
            </thead>
            <tbody className="text-dine-ink-2">
              {doc.lines.map((line, index) => (
                <tr
                  key={`${line.description}-${index}`}
                  className="border-t border-dine-line/70"
                >
                  <td className="py-2 pr-3 text-dine-ink">
                    {line.description}
                  </td>
                  {doc.is_tax_invoice && (
                    <td className="py-2 pr-3 font-mono text-[12px]">
                      {line.hsn_sac}
                    </td>
                  )}
                  <td className="py-2 text-right tabular-nums">{line.qty}</td>
                  <td className="py-2 text-right tabular-nums">
                    {formatPaise(line.unit_paise)}
                  </td>
                  <td className="py-2 text-right tabular-nums text-dine-ink">
                    {formatPaise(line.line_paise)}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>

        <section className="ml-auto max-w-[18rem] border-t border-dine-line pt-4 text-[13px]">
          <Row label="Taxable value" value={doc.taxable_paise} />
          {doc.is_tax_invoice ? (
            <>
              {/* ⚠️ TWO HALVES, NEVER IGST. Restaurant service is supplied
                  where the food is served, so the supply is always
                  intra-state — see `app/invoicing/service.py`. */}
              <Row
                label={`CGST ${(doc.tax_rate_percent / 2).toFixed(2)}%`}
                value={doc.cgst_paise}
              />
              <Row
                label={`SGST ${(doc.tax_rate_percent / 2).toFixed(2)}%`}
                value={doc.sgst_paise}
              />
            </>
          ) : (
            doc.tax_paise > 0 && <Row label="Tax" value={doc.tax_paise} />
          )}
          {doc.delivery_paise > 0 && (
            <Row label="Delivery" value={doc.delivery_paise} />
          )}
          <Row label="Total" value={doc.total_paise} strong />
        </section>

        <footer className="mt-6 border-t border-dine-line pt-4 text-[11.5px] leading-relaxed text-dine-ink-3">
          {doc.is_tax_invoice ? (
            <p>
              This is a computer-generated tax invoice and needs no signature.
              Place of supply: state {doc.supplier_state_code}.
            </p>
          ) : (
            /* ⚠️ SAYS WHAT IT IS AND WHAT IT IS NOT. A diner who needs a tax
               invoice must be able to tell at a glance that this is not one,
               and know who to ask. */
            <p>
              This is a receipt for your order, not a GST tax invoice — this
              restaurant has not supplied a GSTIN to NOKVO Dine. If you need a
              tax invoice, ask the restaurant directly.
            </p>
          )}
          <p className="mt-1">Issued through NOKVO Dine on behalf of the restaurant.</p>
        </footer>
      </article>
    </main>
  );
}

function Party({
  label,
  children,
}: {
  label: string;
  children: React.ReactNode;
}) {
  return (
    <div className="text-[12.5px] leading-relaxed text-dine-ink-2">
      <p className="mb-1 text-[11px] uppercase tracking-[0.07em] text-dine-ink-3">
        {label}
      </p>
      {children}
    </div>
  );
}

function Row({
  label,
  value,
  strong = false,
}: {
  label: string;
  value: number;
  strong?: boolean;
}) {
  return (
    <div
      className={`flex justify-between gap-4 py-1 ${
        strong
          ? "mt-1 border-t border-dine-line pt-2 text-[15px] font-semibold text-dine-ink"
          : "text-dine-ink-2"
      }`}
    >
      <span>{label}</span>
      <span className="tabular-nums">{formatPaise(value)}</span>
    </div>
  );
}
