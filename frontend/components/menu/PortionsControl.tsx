"use client";

import { useState } from "react";

import {
  ApiError,
  adjustPortions,
  getPortionMovements,
  setPortions,
  type InventoryMovement,
  type MenuItem,
} from "@/lib/api";

/**
 * Portions for one dish: how many are left, and the three things a kitchen does
 * about it.
 *
 * ⚠️ **NULL IS NOT ZERO, AND THE WHOLE COMPONENT TURNS ON THAT.** `null` means
 * this kitchen does not count this dish — it is unlimited, and the only control
 * offered is "Count portions". `0` means it prepped some and they are gone, so
 * the dish is switched off and a top-up brings it back. Rendering null as 0
 * would tell every kitchen on the platform that its entire menu had sold out.
 *
 * ⚠️ **AND IT NEVER COMPUTES THE NEW COUNT ITSELF.** Every action posts and
 * takes the `MenuItem` the server returns, because the counter is also moved by
 * orders arriving while this tab is open. A local `remaining - 1` would drift
 * from the kitchen within one service, and the number a cook trusts would be
 * the wrong one.
 *
 * The ledger is behind a disclosure rather than always on screen: "where did my
 * 40 go" is an occasional question, and the answer is long.
 */

/** Rupee-style compactness is wrong for counts — a portion is never fractional,
 *  and a kitchen writes "+10", not "+10.00". */
const SIGNS: Record<string, string> = {
  prep: "prep",
  topup: "made more",
  waste: "waste",
  sale: "sold",
  restock: "order cancelled",
  untracked: "stopped counting",
  correction: "miscount",
};

function when(iso: string): string {
  // Local time, deliberately: a cook reconciling a service is thinking in the
  // clock on the kitchen wall, not in UTC.
  return new Date(iso).toLocaleString(undefined, {
    day: "numeric",
    month: "short",
    hour: "numeric",
    minute: "2-digit",
  });
}

function Ledger({ rows }: { rows: InventoryMovement[] }) {
  if (rows.length === 0) {
    return (
      <p className="py-2 text-[11px] text-neutral-400">
        Nothing has moved yet.
      </p>
    );
  }

  return (
    <ul className="max-h-48 overflow-y-auto py-1">
      {rows.map((row) => (
        <li
          key={row.id}
          className="flex items-baseline gap-2 py-1 text-[11px] tabular-nums"
        >
          <span
            className={`w-10 shrink-0 text-right font-medium ${
              row.delta < 0 ? "text-red-600" : "text-green-600"
            }`}
          >
            {row.delta > 0 ? `+${row.delta}` : row.delta}
          </span>
          <span className="shrink-0 text-neutral-600 dark:text-neutral-400">
            {SIGNS[row.reason] ?? row.reason}
          </span>
          <span className="min-w-0 flex-1 truncate text-neutral-400">
            {row.note ?? ""}
          </span>
          <span className="shrink-0 text-neutral-400">{when(row.created_at)}</span>
          <span className="w-8 shrink-0 text-right text-neutral-400">
            {row.balance_after ?? "—"}
          </span>
        </li>
      ))}
    </ul>
  );
}

export default function PortionsControl({
  item,
  onChange,
}: {
  item: MenuItem;
  /** The server's new row. The parent swaps it into the menu tree — `available`
   *  moves with the counter, so the card's own badge updates from this too. */
  onChange: (updated: MenuItem) => void;
}) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [prepDraft, setPrepDraft] = useState("");
  const [ledger, setLedger] = useState<InventoryMovement[] | null>(null);

  const remaining = item.portions_remaining;
  const tracked = remaining !== null;

  async function run(fn: () => Promise<MenuItem>) {
    setBusy(true);
    try {
      onChange(await fn());
      setError(null);
      // Any movement invalidates an open ledger. Refetching rather than
      // appending locally, for the same reason the counter is not computed
      // here: orders write rows this tab never saw.
      if (ledger !== null) setLedger(await getPortionMovements(item.id));
    } catch (err) {
      setError(
        err instanceof ApiError ? err.message : "Could not update portions.",
      );
    } finally {
      setBusy(false);
    }
  }

  async function toggleLedger() {
    if (ledger !== null) {
      setLedger(null);
      return;
    }
    try {
      setLedger(await getPortionMovements(item.id));
    } catch {
      setError("Could not load the movements.");
    }
  }

  function savePrep() {
    const parsed = Number.parseInt(prepDraft, 10);
    // An unparseable box is a no-op rather than an error: somebody clicked away
    // from an empty field, which is not a mistake worth a red sentence.
    if (!Number.isFinite(parsed) || parsed < 0) return;
    setPrepDraft("");
    void run(() => setPortions(item.id, parsed));
  }

  return (
    <div className="mt-2.5 border-t border-black/5 pt-2.5 dark:border-white/5">
      {!tracked ? (
        <div className="flex items-center gap-2">
          <span className="flex-1 text-[11px] text-neutral-400">
            Portions not counted
          </span>
          <input
            type="number"
            min={0}
            value={prepDraft}
            onChange={(e) => setPrepDraft(e.target.value)}
            onKeyDown={(e) => e.key === "Enter" && savePrep()}
            placeholder="40"
            aria-label={`Portions prepped of ${item.name}`}
            className="w-16 rounded border border-black/10 bg-transparent px-1.5 py-0.5 text-xs tabular-nums dark:border-white/15"
          />
          <button
            onClick={savePrep}
            disabled={busy || prepDraft === ""}
            className="rounded bg-neutral-900 px-2 py-0.5 text-[11px] font-medium text-white transition hover:bg-neutral-700 disabled:opacity-40 dark:bg-white dark:text-neutral-900"
          >
            Count
          </button>
        </div>
      ) : (
        <>
          <div className="flex items-center gap-2">
            <span className="text-xs tabular-nums">
              <span
                className={`font-medium ${
                  remaining === 0
                    ? "text-red-600"
                    : remaining <= 3
                      ? "text-amber-600"
                      : ""
                }`}
              >
                {remaining}
              </span>
              <span className="text-neutral-400">
                {/* "of 40" only while the prep is still the frame of
                    reference. After a top-up the pair no longer describes one
                    number, so the honest thing is to drop the denominator
                    rather than print a ratio that is wrong. */}
                {item.portions_initial !== null && remaining <= item.portions_initial
                  ? ` of ${item.portions_initial} left`
                  : " left"}
              </span>
            </span>

            <span className="flex-1" />

            <button
              onClick={() => void run(() => adjustPortions(item.id, -1, "waste"))}
              disabled={busy || remaining === 0}
              aria-label={`Record one wasted portion of ${item.name}`}
              className="rounded border border-black/10 px-1.5 py-0.5 text-[11px] tabular-nums transition hover:bg-black/5 disabled:opacity-30 dark:border-white/15 dark:hover:bg-white/10"
            >
              −1
            </button>
            <button
              onClick={() => void run(() => adjustPortions(item.id, 10, "topup"))}
              disabled={busy}
              aria-label={`Add ten portions of ${item.name}`}
              className="rounded border border-black/10 px-1.5 py-0.5 text-[11px] tabular-nums transition hover:bg-black/5 disabled:opacity-30 dark:border-white/15 dark:hover:bg-white/10"
            >
              +10
            </button>
            <button
              onClick={toggleLedger}
              aria-expanded={ledger !== null}
              className="rounded px-1.5 py-0.5 text-[11px] text-neutral-500 transition hover:bg-black/5 dark:hover:bg-white/10"
            >
              {ledger !== null ? "Hide" : "Log"}
            </button>
          </div>

          <div className="mt-1.5 flex items-center gap-2">
            <input
              type="number"
              min={0}
              value={prepDraft}
              onChange={(e) => setPrepDraft(e.target.value)}
              onKeyDown={(e) => e.key === "Enter" && savePrep()}
              placeholder="re-prep"
              aria-label={`Set portions prepped of ${item.name}`}
              className="w-16 rounded border border-black/10 bg-transparent px-1.5 py-0.5 text-[11px] tabular-nums dark:border-white/15"
            />
            <button
              onClick={savePrep}
              disabled={busy || prepDraft === ""}
              className="rounded px-1.5 py-0.5 text-[11px] text-neutral-600 transition hover:bg-black/5 disabled:opacity-40 dark:text-neutral-400 dark:hover:bg-white/10"
            >
              Set
            </button>
            <span className="flex-1" />
            <button
              onClick={() => void run(() => setPortions(item.id, null))}
              disabled={busy}
              className="rounded px-1.5 py-0.5 text-[11px] text-neutral-500 transition hover:bg-black/5 dark:hover:bg-white/10"
            >
              Stop counting
            </button>
          </div>

          {ledger !== null && <Ledger rows={ledger} />}
        </>
      )}

      {error && <p className="mt-1 text-[11px] text-red-600">{error}</p>}
    </div>
  );
}
