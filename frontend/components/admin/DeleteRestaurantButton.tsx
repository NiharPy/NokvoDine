"use client";

import { useRouter } from "next/navigation";
import { useState } from "react";

import { ApiError, deleteRestaurant, type RestaurantDeleted } from "@/lib/api";

/**
 * Deleting a restaurant, which is the only irreversible thing staff can do.
 *
 * ⚠️ THE TYPED SLUG IS NOT CEREMONY, AND IT IS NOT A SECOND "ARE YOU SURE".
 * The API requires it (`?confirm=<slug>`) for a specific reason: the id is
 * already in the URL, so confirming with the id would only prove the operator
 * can copy a number they may have mistyped in the first place. Naming the
 * restaurant is an independent statement of *which* one. This dialog mirrors
 * that instead of holding the slug and submitting it automatically — a button
 * that silently supplies the confirmation defeats the guard entirely and
 * leaves the API looking as though it has one.
 *
 * WHY NOT `window.confirm`. It cannot take typed input, and CLAUDE-side the
 * repo already avoids browser modals. More importantly a native dialog cannot
 * show the two things that actually inform the decision: what is about to be
 * destroyed, and the server's refusal when orders are still in flight.
 *
 * THE 409 IS A CONVERSATION, NOT AN ERROR. The server refuses to delete a
 * restaurant with live orders — food somebody is waiting for — and that refusal
 * is overridable by a human who knows better. So it is surfaced as a question
 * with a second button rather than as a red failure the operator has to
 * work around by editing a URL.
 */
export default function DeleteRestaurantButton({
  restaurantId,
  slug,
  name,
}: {
  restaurantId: number;
  slug: string;
  name: string;
}) {
  const router = useRouter();
  const [open, setOpen] = useState(false);
  const [typed, setTyped] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  /** Set when the server refused because orders are still in flight. */
  const [blocked, setBlocked] = useState<string | null>(null);
  const [done, setDone] = useState<RestaurantDeleted | null>(null);

  const matches = typed.trim() === slug;

  async function remove(force: boolean) {
    setBusy(true);
    setError(null);
    try {
      const result = await deleteRestaurant(restaurantId, typed.trim(), force);
      setDone(result);
      // Straight back to the list: this page's subject no longer exists, and
      // `replace` rather than `push` so Back does not return to a detail view
      // of a deleted restaurant.
      //
      // ⚠️ NO `router.refresh()`. It re-renders Server Components, and the list
      // is a client component that fetches in `useEffect` on mount — so the
      // navigation already re-reads the data and a refresh here would only
      // look like it was doing something.
      router.replace("/admin/restaurants");
    } catch (err) {
      if (err instanceof ApiError && err.status === 409) {
        setBlocked(err.message);
      } else {
        setError(
          err instanceof ApiError ? err.message : "Could not delete the restaurant.",
        );
      }
      setBusy(false);
    }
  }

  function reset() {
    setOpen(false);
    setTyped("");
    setError(null);
    setBlocked(null);
  }

  if (!open) {
    return (
      <button
        onClick={() => setOpen(true)}
        className="rounded-lg border border-red-500/40 px-4 py-2 text-sm text-red-700 transition hover:bg-red-500/10 dark:text-red-300"
      >
        Delete
      </button>
    );
  }

  return (
    <div
      role="dialog"
      aria-label={`Delete ${name}`}
      className="w-full max-w-md rounded-xl border border-red-500/30 bg-red-500/5 p-4 text-left"
    >
      <p className="text-sm font-semibold text-red-800 dark:text-red-200">
        Delete {name} permanently?
      </p>
      <p className="mt-2 text-sm text-neutral-700 dark:text-neutral-300">
        This removes the restaurant, its menu, its orders and its WhatsApp
        connection. Orders are what revenue and analytics are calculated from,
        so past figures for this restaurant disappear too.{" "}
        <span className="font-medium">There is no undo.</span>
      </p>

      <label
        htmlFor="confirm-slug"
        className="mt-4 block text-xs uppercase tracking-wide text-neutral-500"
      >
        Type <span className="font-mono text-neutral-700 dark:text-neutral-300">{slug}</span> to confirm
      </label>
      <input
        id="confirm-slug"
        value={typed}
        onChange={(event) => setTyped(event.target.value)}
        autoComplete="off"
        autoFocus
        className="mt-1 w-full rounded-lg border border-black/15 bg-white px-3 py-2 font-mono text-sm dark:border-white/15 dark:bg-neutral-900"
      />

      {blocked ? (
        <div className="mt-3 rounded-lg border border-amber-500/40 bg-amber-500/10 px-3 py-2">
          <p className="text-sm text-amber-900 dark:text-amber-200">{blocked}</p>
          <button
            onClick={() => remove(true)}
            disabled={busy}
            className="mt-2 rounded-lg bg-red-600 px-3 py-1.5 text-sm text-white transition hover:bg-red-700 disabled:opacity-50"
          >
            Delete anyway
          </button>
        </div>
      ) : null}

      {error ? (
        <p role="alert" className="mt-3 text-sm text-red-700 dark:text-red-300">
          {error}
        </p>
      ) : null}

      {done ? (
        <p className="mt-3 text-sm text-neutral-600 dark:text-neutral-400">
          Deleted {done.slug}.
        </p>
      ) : null}

      <div className="mt-4 flex gap-2">
        <button
          onClick={() => remove(false)}
          // Disabled until the slug matches, so the button itself carries the
          // guard rather than relying on the server to bounce it back.
          disabled={!matches || busy}
          className="rounded-lg bg-red-600 px-4 py-2 text-sm text-white transition hover:bg-red-700 disabled:cursor-not-allowed disabled:opacity-50"
        >
          {busy ? "Deleting…" : "Delete permanently"}
        </button>
        <button
          onClick={reset}
          disabled={busy}
          className="rounded-lg border border-black/15 px-4 py-2 text-sm transition hover:bg-black/5 disabled:opacity-50 dark:border-white/15 dark:hover:bg-white/5"
        >
          Cancel
        </button>
      </div>
    </div>
  );
}
