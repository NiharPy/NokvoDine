"use client";

import { useEffect, useState } from "react";

import { EmptyState, PageHeader } from "@/components/PageHeader";
import PrintSheet from "@/components/tables/PrintSheet";
import TableCard from "@/components/tables/TableCard";
import {
  ApiError,
  createTable,
  fetchTableQr,
  getTables,
  type Table,
} from "@/lib/api";

/**
 * The dining room: a table per QR code, and the sheet to print them from.
 * README §189.
 *
 * ⚠️ **THE QR IMAGES ARE FETCHED, NOT POINTED AT.** The route is tenant-scoped
 * behind the session cookie and the console runs on a different origin from the
 * API, where a cross-origin `<img src>` sends no cookie. `fetchTableQr` pulls
 * the bytes with credentials and this page holds the blob URLs — see
 * `lib/api.ts`.
 *
 * ⚠️ **AND THEY ARE REVOKED ON UNMOUNT.** A blob URL is a document-lifetime
 * reference to bytes the browser is holding for us; leaving one per table
 * behind on every visit is a leak that only shows up on a long shift.
 */
export default function TablesPage() {
  const [tables, setTables] = useState<Table[] | null>(null);
  const [qrs, setQrs] = useState<Record<number, string>>({});
  const [label, setLabel] = useState("");
  const [adding, setAdding] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);

  useEffect(() => {
    let active = true;
    getTables()
      .then((next) => {
        if (active) setTables(next);
      })
      .catch((err) => {
        if (active)
          setLoadError(
            err instanceof ApiError ? err.message : "Could not load your tables.",
          );
      });
    return () => {
      active = false;
    };
  }, []);

  // One fetch per table that has a destination, and only for codes not already
  // held. A table renamed or taken out of service keeps its image: the code did
  // not change, so neither did the QR.
  useEffect(() => {
    if (!tables) return;
    let active = true;
    const wanted = tables.filter((table) => table.wa_link && !qrs[table.id]);
    if (wanted.length === 0) return;

    void Promise.all(
      wanted.map(async (table) => {
        try {
          return [table.id, URL.createObjectURL(await fetchTableQr(table.id))] as const;
        } catch {
          // A single code that will not render must not blank the page; the
          // card says "Loading…" and the others are unaffected.
          return null;
        }
      }),
    ).then((loaded) => {
      if (!active) {
        for (const entry of loaded) if (entry) URL.revokeObjectURL(entry[1]);
        return;
      }
      setQrs((held) => {
        const next = { ...held };
        for (const entry of loaded) if (entry) next[entry[0]] = entry[1];
        return next;
      });
    });

    return () => {
      active = false;
    };
  }, [tables, qrs]);

  // Revoked once, when the page goes away — not per render, or an image would
  // vanish the moment anything else on the page changed.
  useEffect(
    () => () => {
      for (const url of Object.values(qrs)) URL.revokeObjectURL(url);
    },
    // eslint-disable-next-line react-hooks/exhaustive-deps -- cleanup only
    [],
  );

  async function add(event: React.FormEvent) {
    event.preventDefault();
    if (!label.trim() || adding) return;
    setAdding(true);
    setError(null);
    try {
      const created = await createTable(label);
      setTables((held) => [...(held ?? []), created]);
      setLabel("");
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Could not add that table.");
    } finally {
      setAdding(false);
    }
  }

  const anyPrintable = (tables ?? []).some((t) => t.active && t.wa_link);

  return (
    <>
      <div className="print:hidden">
        <PageHeader
          title="Tables"
          subtitle="A QR code per table. Diners scan it, and order from their seat."
          action={
            anyPrintable ? (
              <button
                onClick={() => window.print()}
                className="rounded-lg bg-neutral-900 px-3.5 py-2 text-sm font-medium text-white dark:bg-white dark:text-neutral-900"
              >
                Print codes
              </button>
            ) : undefined
          }
        />

        <form onSubmit={add} className="mb-6 flex max-w-sm items-center gap-2">
          <input
            value={label}
            onChange={(event) => setLabel(event.target.value)}
            placeholder="Table 7"
            maxLength={40}
            aria-label="Table name"
            className="min-w-0 flex-1 rounded-lg border border-black/15 bg-transparent px-3 py-2 text-sm dark:border-white/20"
          />
          <button
            type="submit"
            disabled={adding || !label.trim()}
            className="shrink-0 rounded-lg border border-black/15 px-3 py-2 text-sm font-medium disabled:opacity-50 dark:border-white/20"
          >
            Add table
          </button>
        </form>

        {error && (
          <p
            role="alert"
            className="mb-4 rounded-lg border border-red-500/30 bg-red-500/10 px-3 py-2 text-sm text-red-700 dark:text-red-300"
          >
            {error}
          </p>
        )}

        {loadError ? (
          <p role="alert" className="text-sm text-red-700 dark:text-red-300">
            {loadError}
          </p>
        ) : tables === null ? (
          <p className="text-sm text-neutral-500">Loading your tables…</p>
        ) : tables.length === 0 ? (
          <EmptyState title="No tables yet">
            Add a table above and we will mint the code for it. Print the sheet,
            stick one on each table, and a diner who scans it can order without
            getting up.
          </EmptyState>
        ) : (
          <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-3">
            {tables.map((table) => (
              <TableCard
                key={table.id}
                table={table}
                qr={qrs[table.id] ?? null}
                onChange={(updated) =>
                  setTables(
                    (held) =>
                      held?.map((t) => (t.id === updated.id ? updated : t)) ?? null,
                  )
                }
                onRemove={(id) =>
                  setTables((held) => held?.filter((t) => t.id !== id) ?? null)
                }
              />
            ))}
          </div>
        )}
      </div>

      <PrintSheet tables={tables ?? []} qrs={qrs} />
    </>
  );
}
