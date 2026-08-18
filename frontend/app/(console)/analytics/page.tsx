"use client";

import { useEffect, useState } from "react";

import { PageHeader } from "@/components/PageHeader";
import { ApiError, getAnalytics, type AnalyticsSummary } from "@/lib/api";
import { formatPaise } from "@/lib/money";

function Tile({ label, value, hint }: { label: string; value: string; hint?: string }) {
  return (
    <div className="rounded-xl border border-black/10 bg-white p-4 dark:border-white/10 dark:bg-neutral-900">
      <p className="text-xs uppercase tracking-wide text-neutral-500">{label}</p>
      <p className="mt-2 text-2xl font-semibold tabular-nums tracking-tight">{value}</p>
      {hint && <p className="mt-1 text-xs text-neutral-500">{hint}</p>}
    </div>
  );
}

export default function AnalyticsPage() {
  const [data, setData] = useState<AnalyticsSummary | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let active = true;
    getAnalytics()
      .then((d) => active && setData(d))
      .catch(
        (err) =>
          active &&
          setError(err instanceof ApiError ? err.message : "Could not load analytics."),
      );
    return () => {
      active = false;
    };
  }, []);

  // Bars are scaled against the top item, not the total — the point is
  // relative ranking, and a share-of-total scale flattens everything.
  const maxQty = data?.top_items.reduce((m, i) => Math.max(m, i.qty), 0) ?? 0;

  return (
    <>
      <PageHeader
        title="Analytics"
        subtitle="Orders and revenue. Cancelled orders are excluded."
      />

      {error && (
        <p
          role="alert"
          className="mb-6 rounded-lg border border-red-500/30 bg-red-500/10 px-3 py-2 text-sm text-red-700 dark:text-red-300"
        >
          {error}
        </p>
      )}

      {data === null && !error && (
        <p className="text-sm text-neutral-500">Loading…</p>
      )}

      {data && (
        <>
          <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
            <Tile
              label="Orders"
              value={String(data.orders_total)}
              hint={`${data.orders_new} new · ${data.orders_completed} completed`}
            />
            <Tile label="Revenue" value={formatPaise(data.revenue_paise)} />
            <Tile label="Average order" value={formatPaise(data.average_order_paise)} />
            <Tile
              label="Completion"
              value={
                data.orders_total
                  ? `${Math.round((data.orders_completed / data.orders_total) * 100)}%`
                  : "—"
              }
              hint="of orders served"
            />
          </div>

          <section className="mt-10">
            <h2 className="mb-3 text-sm font-semibold uppercase tracking-wide text-neutral-500">
              Top items
            </h2>

            {data.top_items.length === 0 ? (
              <p className="rounded-xl border border-dashed border-black/15 px-4 py-8 text-center text-sm text-neutral-500 dark:border-white/15">
                No orders yet, so nothing to rank.
              </p>
            ) : (
              <ul className="space-y-2.5 rounded-xl border border-black/10 bg-white p-4 dark:border-white/10 dark:bg-neutral-900">
                {data.top_items.map((item) => (
                  <li key={item.name}>
                    <div className="flex items-baseline justify-between gap-3 text-sm">
                      <span className="font-medium">{item.name}</span>
                      <span className="tabular-nums text-neutral-500">
                        {item.qty} sold · {formatPaise(item.revenue_paise)}
                      </span>
                    </div>
                    <div
                      className="mt-1.5 h-1.5 overflow-hidden rounded-full bg-black/5 dark:bg-white/10"
                      role="presentation"
                    >
                      <div
                        className="h-full rounded-full bg-neutral-900 dark:bg-white"
                        style={{
                          width: `${maxQty ? (item.qty / maxQty) * 100 : 0}%`,
                        }}
                      />
                    </div>
                  </li>
                ))}
              </ul>
            )}
          </section>
        </>
      )}
    </>
  );
}
