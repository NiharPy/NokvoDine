"use client";

import { useCallback, useEffect, useRef, useState } from "react";

import {
  ApiError,
  menuImports,
  type ImportItem,
  type MenuImport as Import,
} from "@/lib/api";
import { paiseToRupeeInput, parseRupeesToPaise } from "@/lib/money";

/**
 * Reading a restaurant's menu PDF, and deciding what to keep.
 *
 * ONE COMPONENT, TWO CONSOLES. The rep uses it standing in the restaurant with
 * the menu in hand; the owner uses it later when the menu changes. Only the
 * base path differs, so it is a prop rather than a role check — the backend
 * already keeps those two route families apart and this must not invent a
 * third opinion about which one a caller belongs to.
 *
 * THE REVIEW IS THE PRODUCT. Extraction is a machine reading a PDF, and it
 * will be wrong about something on every menu it touches. What this screen is
 * for is making the wrongness cheap to find and fix: the line each dish was
 * read from sits under it, a missing price is an empty field rather than a
 * zero, and nothing is created until somebody presses Publish.
 */

type Props = {
  /** `MERCHANT_IMPORTS`, or `staffImports(restaurantId)`. */
  base: string;
  /** Called after a successful publish, with what was created. */
  onPublished?: (items: number) => void;
};

const POLL_MS = 2500;

function StatusLine({ record }: { record: Import }) {
  if (record.status === "failed") {
    return (
      <p
        role="alert"
        className="rounded-lg border border-red-500/30 bg-red-500/10 px-3 py-2 text-sm text-red-700 dark:text-red-300"
      >
        {record.last_error ?? "That menu could not be read."}
      </p>
    );
  }
  if (record.status === "uploaded" || record.status === "extracting") {
    return (
      <p className="text-sm text-neutral-500">
        Reading {record.filename}
        {record.page_count > 0 && ` — ${record.page_count} pages`}… this takes
        a moment per page.
      </p>
    );
  }
  return null;
}

function Row({
  item,
  busy,
  onChange,
}: {
  item: ImportItem;
  busy: boolean;
  onChange: (patch: Partial<ImportItem>) => void;
}) {
  // Held locally so typing a price doesn't round-trip on every keystroke; the
  // API only hears about it on blur.
  const [price, setPrice] = useState(
    item.price_paise === null ? "" : paiseToRupeeInput(item.price_paise),
  );
  const [name, setName] = useState(item.name);

  const missingPrice = item.price_paise === null;
  const rejected = item.decision === "rejected";

  function commitPrice() {
    const trimmed = price.trim();
    if (!trimmed) return;
    const paise = parseRupeesToPaise(trimmed);
    if (paise === null || paise === item.price_paise) return;
    onChange({ price_paise: paise });
  }

  return (
    <tr
      className={`border-b border-black/5 align-top last:border-0 dark:border-white/5 ${
        rejected ? "opacity-45" : ""
      }`}
    >
      <td className="py-2 pr-3">
        <input
          type="checkbox"
          checked={item.decision === "accepted"}
          disabled={busy || missingPrice}
          onChange={(e) =>
            onChange({ decision: e.target.checked ? "accepted" : "rejected" })
          }
          aria-label={`Include ${item.name}`}
          className="mt-1 h-4 w-4"
        />
      </td>

      <td className="py-2 pr-3">
        <input
          value={name}
          disabled={busy}
          onChange={(e) => setName(e.target.value)}
          onBlur={() => name.trim() && name !== item.name && onChange({ name })}
          className="w-full rounded border border-transparent bg-transparent px-1 py-0.5 text-sm hover:border-black/15 focus:border-neutral-500 focus:outline-none dark:hover:border-white/15"
        />
        {item.source_text && (
          // The evidence. A reviewer checking a suspicious row should not have
          // to go and find the PDF.
          <span className="mt-0.5 block truncate px-1 font-mono text-[11px] text-neutral-400">
            p{item.page} · {item.source_text}
          </span>
        )}
      </td>

      <td className="py-2 pr-3 text-sm text-neutral-500">
        {item.category_title}
      </td>

      <td className="py-2 pr-3">
        <div className="flex items-center gap-1">
          <span className="text-sm text-neutral-400">₹</span>
          <input
            value={price}
            disabled={busy}
            inputMode="decimal"
            placeholder={missingPrice ? "needed" : ""}
            onChange={(e) => setPrice(e.target.value)}
            onBlur={commitPrice}
            className={`w-20 rounded border bg-transparent px-1 py-0.5 text-right text-sm tabular-nums focus:outline-none ${
              missingPrice
                ? "border-amber-500/60 bg-amber-500/5 focus:border-amber-500"
                : "border-transparent hover:border-black/15 focus:border-neutral-500 dark:hover:border-white/15"
            }`}
          />
        </div>
        {missingPrice && (
          <span className="mt-0.5 block text-[11px] text-amber-600 dark:text-amber-400">
            couldn&apos;t read this
          </span>
        )}
      </td>

      <td className="py-2">
        <button
          type="button"
          disabled={busy}
          onClick={() => onChange({ veg: !item.veg })}
          aria-label={item.veg ? "Vegetarian" : "Non-vegetarian"}
          className={`flex h-4 w-4 items-center justify-center rounded-sm border ${
            item.veg ? "border-green-600" : "border-red-600"
          }`}
        >
          <span
            className={`block h-1.5 w-1.5 rounded-full ${
              item.veg ? "bg-green-600" : "bg-red-600"
            }`}
          />
        </button>
      </td>
    </tr>
  );
}

export default function MenuImport({ base, onPublished }: Props) {
  const api = menuImports(base);

  const [record, setRecord] = useState<Import | null>(null);
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const [done, setDone] = useState<string | null>(null);
  const fileRef = useRef<HTMLInputElement>(null);

  const reading =
    record?.status === "uploaded" || record?.status === "extracting";

  // Poll only while the server is actually working. An interval that keeps
  // running after `ready` is a request every 2.5s for as long as the reviewer
  // takes — which on a sixty-dish menu is a long time.
  useEffect(() => {
    if (!record || !reading) return;
    const id = setInterval(async () => {
      try {
        setRecord(await api.get(record.id));
      } catch {
        // A blip mid-read is not worth interrupting the reviewer; the next
        // tick tries again, and a genuinely dead import ends up `failed`.
      }
    }, POLL_MS);
    return () => clearInterval(id);
  }, [record, reading, api]);

  const guard = useCallback(async (action: () => Promise<void>) => {
    setBusy(true);
    setProblem(null);
    try {
      await action();
    } catch (err) {
      setProblem(
        err instanceof ApiError ? err.message : "That didn't work. Try again.",
      );
    } finally {
      setBusy(false);
    }
  }, []);

  async function onFile(file: File) {
    setDone(null);
    await guard(async () => {
      setRecord(await api.upload(file));
    });
    if (fileRef.current) fileRef.current.value = "";
  }

  const items = record?.items ?? [];
  const accepted = items.filter((i) => i.decision === "accepted");
  const unpriced = items.filter((i) => i.price_paise === null);

  if (done) {
    return (
      <section className="rounded-xl border border-emerald-500/30 bg-emerald-500/5 p-5">
        <h2 className="text-sm font-semibold uppercase tracking-wide text-emerald-700 dark:text-emerald-300">
          Menu added
        </h2>
        <p className="mt-2 text-base">{done}</p>
        <button
          onClick={() => {
            setDone(null);
            setRecord(null);
          }}
          className="mt-4 rounded-lg border border-black/15 px-3 py-1.5 text-sm transition hover:bg-black/5 dark:border-white/15 dark:hover:bg-white/5"
        >
          Import another PDF
        </button>
      </section>
    );
  }

  return (
    <section className="rounded-xl border border-black/10 bg-white p-5 dark:border-white/10 dark:bg-neutral-900">
      <h2 className="text-sm font-semibold uppercase tracking-wide text-neutral-500">
        Import a menu from PDF
      </h2>

      {problem && (
        <p
          role="alert"
          className="mt-4 rounded-lg border border-red-500/30 bg-red-500/10 px-3 py-2 text-sm text-red-700 dark:text-red-300"
        >
          {problem}
        </p>
      )}

      {!record && (
        <>
          <p className="mt-3 max-w-prose text-sm text-neutral-600 dark:text-neutral-400">
            Upload the restaurant&apos;s own menu PDF. Every dish it finds is
            shown for you to check before anything is added — nothing reaches
            diners until you press Publish.
          </p>
          <input
            ref={fileRef}
            type="file"
            accept="application/pdf,.pdf"
            disabled={busy}
            onChange={(e) => {
              const file = e.target.files?.[0];
              if (file) onFile(file);
            }}
            className="mt-4 block w-full text-sm file:mr-3 file:rounded-lg file:border-0 file:bg-neutral-900 file:px-4 file:py-2 file:text-sm file:font-medium file:text-white hover:file:bg-neutral-700 dark:file:bg-white dark:file:text-neutral-900"
          />
          <p className="mt-2 text-xs text-neutral-500">
            PDFs only, up to 10 MB. A scan or a photo of a menu can&apos;t be
            read — it needs a PDF exported from the original document.
          </p>
        </>
      )}

      {record && (
        <div className="mt-4">
          <StatusLine record={record} />

          {record.status === "failed" && (
            <button
              onClick={() => setRecord(null)}
              className="mt-3 rounded-lg border border-black/15 px-3 py-1.5 text-sm transition hover:bg-black/5 dark:border-white/15 dark:hover:bg-white/5"
            >
              Try another PDF
            </button>
          )}

          {record.status === "ready" && (
            <>
              <div className="flex flex-wrap items-center justify-between gap-3">
                <p className="text-sm text-neutral-600 dark:text-neutral-400">
                  <strong>{items.length}</strong> dishes found in{" "}
                  {record.filename}. {accepted.length} selected.
                  {unpriced.length > 0 && (
                    <span className="text-amber-600 dark:text-amber-400">
                      {" "}
                      {unpriced.length} need a price.
                    </span>
                  )}
                </p>
                <div className="flex gap-2">
                  <button
                    disabled={busy}
                    onClick={() =>
                      guard(async () =>
                        setRecord(await api.decideAll(record.id, "accepted", true)),
                      )
                    }
                    className="rounded-lg border border-black/15 px-3 py-1.5 text-sm transition hover:bg-black/5 disabled:opacity-50 dark:border-white/15 dark:hover:bg-white/5"
                  >
                    Select all with a price
                  </button>
                  <button
                    disabled={busy}
                    onClick={() =>
                      guard(async () =>
                        setRecord(await api.decideAll(record.id, "rejected")),
                      )
                    }
                    className="rounded-lg border border-black/15 px-3 py-1.5 text-sm transition hover:bg-black/5 disabled:opacity-50 dark:border-white/15 dark:hover:bg-white/5"
                  >
                    Clear
                  </button>
                </div>
              </div>

              <div className="mt-4 overflow-x-auto">
                <table className="w-full min-w-[34rem] border-collapse">
                  <thead>
                    <tr className="border-b border-black/10 text-left text-xs uppercase tracking-wide text-neutral-500 dark:border-white/10">
                      <th className="pb-2 pr-3 font-medium">Add</th>
                      <th className="pb-2 pr-3 font-medium">Dish</th>
                      <th className="pb-2 pr-3 font-medium">Section</th>
                      <th className="pb-2 pr-3 font-medium">Price</th>
                      <th className="pb-2 font-medium">Veg</th>
                    </tr>
                  </thead>
                  <tbody>
                    {items.map((item) => (
                      <Row
                        key={item.id}
                        item={item}
                        busy={busy}
                        onChange={(patch) =>
                          guard(async () =>
                            setRecord(
                              await api.updateItem(record.id, item.id, patch),
                            ),
                          )
                        }
                      />
                    ))}
                  </tbody>
                </table>
              </div>

              <div className="mt-5 flex items-center gap-3">
                <button
                  disabled={busy || accepted.length === 0}
                  onClick={() =>
                    guard(async () => {
                      const result = await api.publish(record.id);
                      setDone(
                        `${result.items_created} dishes added` +
                          (result.categories_created > 0
                            ? ` across ${result.categories_created} new sections.`
                            : "."),
                      );
                      onPublished?.(result.items_created);
                    })
                  }
                  className="rounded-lg bg-neutral-900 px-4 py-2 text-sm font-medium text-white transition hover:bg-neutral-700 disabled:opacity-50 dark:bg-white dark:text-neutral-900 dark:hover:bg-neutral-200"
                >
                  {busy
                    ? "Working…"
                    : `Publish ${accepted.length} ${
                        accepted.length === 1 ? "dish" : "dishes"
                      }`}
                </button>
                <button
                  disabled={busy}
                  onClick={() =>
                    guard(async () => {
                      await api.discard(record.id);
                      setRecord(null);
                    })
                  }
                  className="text-sm text-neutral-500 underline underline-offset-4"
                >
                  Discard this import
                </button>
              </div>
            </>
          )}
        </div>
      )}
    </section>
  );
}
