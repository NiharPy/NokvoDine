import type { Table } from "@/lib/api";

/**
 * The sheet an owner prints, cuts up and sticks on the tables.
 *
 * ⚠️ **`window.print()` IS THE EXPORT, AND THERE IS NO PDF LIBRARY IN THIS
 * STACK.** `app/h/[token]/document/[code]/page.tsx` says so for tax invoices
 * and the same holds here: the browser's print dialog saves a PDF, and
 * `@media print` does the work. A server-rendered PDF would be a new dependency
 * for a page that is already a page.
 *
 * ⚠️ **IT LIVES ON THE TABLES PAGE RATHER THAN BEHIND ITS OWN ROUTE**, hidden
 * until print. The QR images are authenticated blob URLs this page has already
 * fetched; a second route would have to fetch them again, and a print dialog
 * opened against a half-loaded page prints empty squares.
 *
 * Inactive tables are left out — a sheet that includes a table nobody is
 * seating people at wastes the page and invites somebody to stick it back on.
 *
 * ⚠️ **NO RESTAURANT NAME ON IT, DELIBERATELY.** `User` does not carry one and
 * fetching the restaurant just to letterhead a sheet is a request for
 * decoration. What has to be legible once the page is cut up is the table's own
 * label, and that is on every card.
 */
export default function PrintSheet({
  tables,
  qrs,
}: {
  tables: Table[];
  qrs: Record<number, string>;
}) {
  const printable = tables.filter((table) => table.active && table.wa_link);

  return (
    <div className="hidden print:block">
      <h1 className="mb-6 text-lg font-semibold">
        Scan to order from your table
      </h1>

      <div className="grid grid-cols-2 gap-6">
        {printable.map((table) => (
          <figure
            key={table.id}
            /* `break-inside-avoid` so a card is never split across two sheets —
               half a QR code is a sticker nobody can scan. */
            className="break-inside-avoid rounded-lg border border-black/25 p-4 text-center"
          >
            {qrs[table.id] && (
              // eslint-disable-next-line @next/next/no-img-element -- a blob
              // URL from an authenticated fetch; see `TableCard`.
              <img
                src={qrs[table.id]}
                alt=""
                className="mx-auto h-40 w-40 object-contain"
              />
            )}
            <figcaption className="mt-3">
              <span className="block text-base font-semibold">{table.label}</span>
              {/* Printed under the code so a diner whose camera will not focus
                  can type it instead. */}
              <span className="mt-0.5 block font-mono text-[10px] text-neutral-600">
                {table.code}
              </span>
            </figcaption>
          </figure>
        ))}
      </div>
    </div>
  );
}
