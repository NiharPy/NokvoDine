"use client";

import Link from "next/link";
import { useCallback, useEffect, useState } from "react";

import { PageHeader, EmptyState } from "@/components/PageHeader";
import SavedDrafts from "@/components/admin/SavedDrafts";
import {
  ApiError,
  listRestaurants,
  type AdminRestaurantRow,
  type ConnectionStatus,
} from "@/lib/api";
import { NO_CONNECTION, STATUS_LABEL, TONE_CLASS } from "@/lib/whatsapp";

/**
 * Every restaurant on NOKVO.
 *
 * A card grid rather than a table, matching every other list in this app — and
 * it earns it here for a second reason: a rep turns the laptop toward an owner,
 * and rows of a dense table read worse across a counter than cards do.
 *
 * The search box is debounced rather than fired per keystroke. This endpoint
 * joins two tables across every tenant; a request per character is a request
 * per character three hundred rows wide.
 */
const DEBOUNCE_MS = 300;

function StatusPill({ status }: { status: ConnectionStatus }) {
  const { label, tone } = STATUS_LABEL[status];
  return (
    <span className={`rounded-full px-2 py-0.5 text-xs ${TONE_CLASS[tone]}`}>
      {label}
    </span>
  );
}

function RestaurantCard({ row }: { row: AdminRestaurantRow }) {
  return (
    <Link
      href={`/admin/restaurants/${row.id}`}
      className="block rounded-xl border border-black/10 bg-white p-4 transition hover:border-black/25 dark:border-white/10 dark:bg-neutral-900 dark:hover:border-white/25"
    >
      <div className="flex items-start justify-between gap-3">
        <div className="min-w-0">
          <h3 className="truncate font-medium">{row.name}</h3>
          <p className="mt-0.5 truncate font-mono text-xs text-neutral-500">
            {row.slug}
          </p>
        </div>
        <StatusPill status={row.whatsapp?.status ?? NO_CONNECTION} />
      </div>

      <dl className="mt-4 flex flex-wrap gap-x-6 gap-y-2 text-sm">
        {row.cuisine && (
          <div>
            <dt className="text-xs uppercase tracking-wide text-neutral-500">
              Cuisine
            </dt>
            <dd className="mt-0.5">{row.cuisine}</dd>
          </div>
        )}
        {row.whatsapp?.display_phone_number && (
          <div>
            <dt className="text-xs uppercase tracking-wide text-neutral-500">
              Number
            </dt>
            <dd className="mt-0.5 tabular-nums">
              {row.whatsapp.display_phone_number}
            </dd>
          </div>
        )}
      </dl>

      {(row.is_demo || !row.accepts_orders) && (
        <div className="mt-3 flex gap-2">
          {row.is_demo && (
            <span className="rounded-full bg-neutral-500/10 px-2 py-0.5 text-xs text-neutral-600 dark:text-neutral-300">
              Demo listing
            </span>
          )}
          {!row.accepts_orders && (
            <span className="rounded-full bg-amber-500/10 px-2 py-0.5 text-xs text-amber-700 dark:text-amber-300">
              Paused
            </span>
          )}
        </div>
      )}
    </Link>
  );
}

export default function RestaurantsPage() {
  const [rows, setRows] = useState<AdminRestaurantRow[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [query, setQuery] = useState("");
  const [includeDemo, setIncludeDemo] = useState(false);

  const load = useCallback((q: string, demo: boolean) => {
    let active = true;
    listRestaurants({ q: q || undefined, includeDemo: demo })
      .then((next) => {
        if (!active) return;
        setRows(next);
        setError(null);
      })
      .catch((err) => {
        if (!active) return;
        setError(
          err instanceof ApiError ? err.message : "Could not load restaurants.",
        );
      });
    return () => {
      active = false;
    };
  }, []);

  useEffect(() => {
    const timer = setTimeout(() => load(query, includeDemo), DEBOUNCE_MS);
    return () => clearTimeout(timer);
  }, [query, includeDemo, load]);

  return (
    <>
      <PageHeader
        title="Restaurants"
        subtitle="Every restaurant on NOKVO."
        action={
          <Link
            href="/admin/restaurants/new"
            className="rounded-lg bg-neutral-900 px-4 py-2 text-sm font-medium text-white transition hover:bg-neutral-700 dark:bg-white dark:text-neutral-900 dark:hover:bg-neutral-200"
          >
            New restaurant
          </Link>
        }
      />

      {/* Above the restaurant list and outside it: a parked onboarding is not
          a restaurant, and §124's line is that nothing is real until the
          wizard's create step. */}
      <SavedDrafts />

      <div className="mb-6 flex flex-wrap items-center gap-4">
        <input
          value={query}
          onChange={(event) => setQuery(event.target.value)}
          placeholder="Search by name or slug"
          aria-label="Search restaurants"
          className="w-full max-w-xs rounded-lg border border-black/15 bg-transparent px-3 py-2 text-sm outline-none transition focus:border-neutral-500 dark:border-white/15"
        />
        <label className="flex items-center gap-2 text-sm text-neutral-600 dark:text-neutral-400">
          <input
            type="checkbox"
            checked={includeDemo}
            onChange={(event) => setIncludeDemo(event.target.checked)}
            className="rounded border-black/25 dark:border-white/25"
          />
          Include demo listings
        </label>
        {rows && (
          <span className="rounded-full bg-black/5 px-2 py-0.5 text-xs tabular-nums dark:bg-white/10">
            {rows.length}
          </span>
        )}
      </div>

      {error && (
        <p
          role="alert"
          className="mb-5 rounded-lg border border-red-500/30 bg-red-500/10 px-3 py-2 text-sm text-red-700 dark:text-red-300"
        >
          {error}
        </p>
      )}

      {rows === null && !error && (
        <p className="text-sm text-neutral-500">Loading restaurants…</p>
      )}

      {rows?.length === 0 && (
        <EmptyState title={query ? "Nothing matched" : "No restaurants yet"}>
          {query
            ? "No restaurant matches that name or slug. Demo listings are hidden unless you ask for them."
            : "Create the first one, then connect its WhatsApp number while you are with the owner."}
        </EmptyState>
      )}

      {rows && rows.length > 0 && (
        <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-3">
          {rows.map((row) => (
            <RestaurantCard key={row.id} row={row} />
          ))}
        </div>
      )}
    </>
  );
}
