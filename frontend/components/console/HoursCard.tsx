"use client";

import { useState } from "react";

import { ApiError, setHours, type HoursSettings } from "@/lib/api";

/**
 * When this kitchen takes orders.
 *
 * ⚠️ **THE EMPTY STATE IS "ALWAYS OPEN", AND IT HAS TO SAY SO BEFORE THE TAP.**
 * `admission.is_open_at` returns true on NULLs — every restaurant row that
 * predates the feature has them, and it must not retroactively close any of
 * them — so clearing both fields does not close the kitchen, it stops it ever
 * refusing on time. An owner who reads "no hours set" as "closed" would
 * discover the opposite from a 3am order.
 *
 * ⚠️ **BOTH OR NEITHER, AND THE BUTTON ENFORCES IT RATHER THAN THE SERVER'S
 * 422.** One time cannot answer "is it open?", and a half-saved pair reads as
 * always open — configured-looking and behaving as though it were not. The
 * server refuses it too; this is what stops somebody meeting that refusal.
 *
 * ⚠️ **AND THE DINER-FACING LINE IS SHOWN BACK, NOT EDITED.** `restaurants.hours`
 * is the sentence in the greeting and the server derives it from these two
 * times, so the words a diner reads cannot drift from the window the bot
 * enforces. Printing it here is how an owner sees what they just advertised.
 *
 * Same conventions as the rest of this console: plain `useState`, no optimistic
 * updates — the server's answer is what renders.
 */

/** `"23:00:00"` from the API, `"23:00"` for an `<input type="time">`. */
const forInput = (value: string | null) => (value ? value.slice(0, 5) : "");

export default function HoursCard({
  hours,
  onChange,
}: {
  hours: HoursSettings;
  onChange: (updated: HoursSettings) => void;
}) {
  const [opens, setOpens] = useState(forInput(hours.opens_at));
  const [closes, setCloses] = useState(forInput(hours.closes_at));
  const [busy, setBusy] = useState(false);
  const [saved, setSaved] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const half = Boolean(opens) !== Boolean(closes);
  const unchanged =
    opens === forInput(hours.opens_at) && closes === forInput(hours.closes_at);

  async function save() {
    setBusy(true);
    setError(null);
    setSaved(false);
    try {
      onChange(await setHours(opens || null, closes || null));
      setSaved(true);
    } catch (err) {
      setError(
        err instanceof ApiError ? err.message : "Could not save those hours.",
      );
    } finally {
      setBusy(false);
    }
  }

  return (
    <section className="rounded-xl border border-black/10 bg-white p-5 dark:border-white/10 dark:bg-neutral-900">
      <div className="flex flex-wrap items-baseline justify-between gap-2">
        <h2 className="text-sm font-semibold">Opening hours</h2>
        <span
          className={`rounded-full px-2 py-0.5 text-[11px] font-medium ${
            hours.open_now
              ? "bg-emerald-500/10 text-emerald-700 dark:text-emerald-300"
              : "bg-amber-500/10 text-amber-800 dark:text-amber-300"
          }`}
        >
          {hours.open_now ? "Open now" : "Closed now"}
        </span>
      </div>

      <p className="mt-1.5 text-sm text-neutral-600 dark:text-neutral-400">
        Orders outside these hours are refused before the kitchen sees them.
        Times are in {hours.timezone}.
      </p>

      <div className="mt-4 flex flex-wrap items-end gap-3">
        <label className="block text-xs font-medium">
          Opens at
          <input
            type="time"
            value={opens}
            onChange={(event) => setOpens(event.target.value)}
            className="mt-1 block rounded-lg border border-black/15 bg-transparent px-3 py-2 text-sm dark:border-white/15"
          />
        </label>
        <label className="block text-xs font-medium">
          Closes at
          <input
            type="time"
            value={closes}
            onChange={(event) => setCloses(event.target.value)}
            className="mt-1 block rounded-lg border border-black/15 bg-transparent px-3 py-2 text-sm dark:border-white/15"
          />
        </label>
        <button
          disabled={busy || half || unchanged}
          onClick={() => void save()}
          className="rounded-lg bg-neutral-900 px-4 py-2 text-sm font-medium text-white disabled:opacity-50 dark:bg-white dark:text-neutral-900"
        >
          {busy ? "Saving…" : "Save hours"}
        </button>
      </div>

      {/* Past midnight is an ordinary kitchen, and the one thing an owner is
          most likely to think is a mistake. Said plainly rather than left to be
          discovered. */}
      <p className="mt-3 text-xs text-neutral-500">
        Closing after midnight is fine — 18:00 to 02:00 means you serve until
        2am.
      </p>

      {half && (
        <p role="alert" className="mt-2 text-xs text-amber-700 dark:text-amber-300">
          Set both times, or clear both. One alone cannot say whether you are
          open.
        </p>
      )}

      {!opens && !closes && (
        <p className="mt-2 text-xs text-neutral-500">
          Nothing set, so the kitchen is treated as <strong>always open</strong>{" "}
          and no order is ever refused for being out of hours.
        </p>
      )}

      {hours.hours && (
        <p className="mt-2 text-xs text-neutral-500">
          Diners are told: <strong>open {hours.hours}</strong>
        </p>
      )}

      {saved && (
        <p role="status" className="mt-2 text-xs text-emerald-700 dark:text-emerald-400">
          Saved.
        </p>
      )}
      {error && (
        <p role="alert" className="mt-2 text-xs text-red-600 dark:text-red-400">
          {error}
        </p>
      )}
    </section>
  );
}
