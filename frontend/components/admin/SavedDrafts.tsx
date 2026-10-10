"use client";

import { useCallback, useEffect, useState } from "react";
import Link from "next/link";

import {
  ApiError,
  deleteOnboardingDraft,
  listOnboardingDrafts,
  type OnboardingDraftSummary,
} from "@/lib/api";
import { STEPS } from "@/components/admin/onboarding/draft";

/**
 * Onboardings somebody parked, and the way back into them.
 *
 * ⚠️ **A PARKED DRAFT IS NOT A RESTAURANT, SO THIS IS NOT THE RESTAURANT
 * LIST.** It sits above it as its own section rather than as rows mixed in:
 * §124's line is that nothing exists server-side until the wizard's create
 * step, and a half-finished visit rendered beside live kitchens — with no slug,
 * no plan and no ability to take an order — is exactly the "row that looks
 * real and does nothing" that line exists to prevent.
 *
 * ⚠️ **AND IT RENDERS NOTHING WHEN THERE ARE NONE.** An empty "Saved drafts"
 * heading on a page a rep opens twenty times a day is a permanent reminder of
 * an absence. The section appears when it has something to say.
 *
 * ⚠️ DRAFTS ARE NOT FILTERED TO THE VIEWER, and the list says whose each one
 * was. A rep on leave should not be the reason an owner waits.
 */

/** The step's own short label, so the list and the wizard's rail agree. A
 *  parked step that no longer exists falls back to its raw value rather than
 *  rendering "undefined" — a draft can outlive a rename. */
function stepLabel(step: string): string {
  return STEPS.find((entry) => entry.id === step)?.short ?? step;
}

function ago(iso: string): string {
  const seconds = Math.max(0, (Date.now() - new Date(iso).getTime()) / 1000);
  if (seconds < 90) return "just now";
  const minutes = Math.round(seconds / 60);
  if (minutes < 60) return `${minutes}m ago`;
  const hours = Math.round(minutes / 60);
  if (hours < 24) return `${hours}h ago`;
  const days = Math.round(hours / 24);
  return days === 1 ? "yesterday" : `${days}d ago`;
}

export default function SavedDrafts() {
  const [rows, setRows] = useState<OnboardingDraftSummary[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [removing, setRemoving] = useState<number | null>(null);

  const load = useCallback(() => {
    let active = true;
    listOnboardingDrafts()
      .then((next) => active && setRows(next))
      .catch((err) => {
        if (!active) return;
        // ⚠️ A FAILURE HERE MUST NOT BREAK THE RESTAURANT LIST. This is an
        // extra section on somebody else's page; it reports quietly and the
        // page below it still works.
        setRows([]);
        setError(
          err instanceof ApiError ? err.message : "Could not load saved drafts.",
        );
      });
    return () => {
      active = false;
    };
  }, []);

  useEffect(() => load(), [load]);

  async function discard(id: number) {
    setRemoving(id);
    setError(null);
    try {
      await deleteOnboardingDraft(id);
      setRows((previous) => (previous ?? []).filter((row) => row.id !== id));
    } catch (err) {
      setError(
        err instanceof ApiError ? err.message : "Could not delete that draft.",
      );
    } finally {
      setRemoving(null);
    }
  }

  // Nothing parked, or not loaded yet: say nothing at all.
  if (rows === null || (rows.length === 0 && !error)) return null;

  return (
    <section className="mb-6 rounded-xl border border-black/10 p-5 dark:border-white/10">
      <h2 className="text-sm font-semibold uppercase tracking-wide text-neutral-500">
        Saved drafts
      </h2>
      <p className="mt-1 text-sm text-neutral-600 dark:text-neutral-400">
        Onboardings nobody has finished. Nothing here exists as a restaurant
        yet — no name is reserved and nothing can take an order.
      </p>

      {error && (
        <p role="alert" className="mt-3 text-sm text-red-700 dark:text-red-300">
          {error}
        </p>
      )}

      <ul className="mt-4 space-y-2">
        {rows.map((row) => (
          <li
            key={row.id}
            className="flex flex-wrap items-center gap-3 rounded-lg border border-black/10 px-3 py-2.5 dark:border-white/10"
          >
            <div className="min-w-0 flex-1">
              <p className="truncate text-sm font-medium">{row.name}</p>
              <p className="mt-0.5 text-xs text-neutral-500">
                {stepLabel(row.step)} · {ago(row.updated_at)}
              </p>
            </div>
            {/* ⚠️ THE ID CARRIES THE RESUME, NOT A COPY OF THE DRAFT. The
                wizard fetches the payload itself and runs it through
                `persist.fromPayload`, so an old shape is repaired in the one
                place that knows how — see §217. */}
            <Link
              href={`/admin/restaurants/new?draft=${row.id}`}
              className="rounded-lg border border-black/15 px-3 py-1.5 text-sm font-medium transition hover:bg-black/5 dark:border-white/15 dark:hover:bg-white/5"
            >
              Resume
            </Link>
            <button
              type="button"
              onClick={() => discard(row.id)}
              disabled={removing === row.id}
              aria-label={`Delete the saved draft for ${row.name}`}
              className="rounded-lg px-2 py-1.5 text-sm text-neutral-500 transition hover:bg-black/5 hover:text-red-700 disabled:opacity-50 dark:hover:bg-white/5 dark:hover:text-red-300"
            >
              {removing === row.id ? "…" : "Delete"}
            </button>
          </li>
        ))}
      </ul>
    </section>
  );
}
