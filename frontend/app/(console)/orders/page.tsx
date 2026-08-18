"use client";

import { useEffect, useState } from "react";

import { PageHeader } from "@/components/PageHeader";
import { ApiError, getOrders, setOrderStatus, type Order } from "@/lib/api";
import { formatPaise, timeAgo } from "@/lib/money";

function OrderCard({
  order,
  onMove,
  busy,
}: {
  order: Order;
  onMove: (order: Order, to: "new" | "completed") => void;
  busy: boolean;
}) {
  const isNew = order.status === "new";

  return (
    <article className="rounded-xl border border-black/10 bg-white p-4 dark:border-white/10 dark:bg-neutral-900">
      <div className="flex flex-wrap items-baseline justify-between gap-2">
        <div>
          <h3 className="font-mono text-sm font-semibold">{order.code}</h3>
          <p className="mt-0.5 text-sm text-neutral-500">
            {order.diner_name ?? order.diner_wa_id} · {timeAgo(order.created_at)}
          </p>
        </div>
        {order.is_demo && (
          <span className="rounded-full border border-amber-500/40 bg-amber-500/10 px-2 py-0.5 text-xs text-amber-700 dark:text-amber-400">
            demo
          </span>
        )}
      </div>

      <ul className="mt-4 space-y-1.5 border-t border-black/5 pt-3 text-sm dark:border-white/5">
        {order.items.map((item) => (
          <li key={item.id} className="flex justify-between gap-3">
            <span className="text-neutral-700 dark:text-neutral-300">
              {item.name}
              {item.spice && (
                <span className="text-neutral-500"> ({item.spice})</span>
              )}
              {item.qty > 1 && <span className="text-neutral-500"> ×{item.qty}</span>}
            </span>
            <span className="tabular-nums text-neutral-500">
              {formatPaise(item.line_total_paise)}
            </span>
          </li>
        ))}
      </ul>

      <dl className="mt-3 space-y-1 border-t border-black/5 pt-3 text-sm dark:border-white/5">
        {[
          ["Subtotal", order.subtotal_paise],
          ["GST", order.tax_paise],
          ["Delivery", order.delivery_paise],
        ].map(([label, value]) => (
          <div key={label as string} className="flex justify-between text-neutral-500">
            <dt>{label}</dt>
            <dd className="tabular-nums">{formatPaise(value as number)}</dd>
          </div>
        ))}
        <div className="flex justify-between border-t border-black/5 pt-1.5 font-medium dark:border-white/5">
          <dt>Total</dt>
          <dd className="tabular-nums">{formatPaise(order.total_paise)}</dd>
        </div>
      </dl>

      <button
        onClick={() => onMove(order, isNew ? "completed" : "new")}
        disabled={busy}
        className={`mt-4 w-full rounded-lg px-3 py-2 text-sm font-medium transition disabled:opacity-50 ${
          isNew
            ? "bg-neutral-900 text-white hover:bg-neutral-700 dark:bg-white dark:text-neutral-900 dark:hover:bg-neutral-200"
            : "border border-black/15 hover:bg-black/5 dark:border-white/15 dark:hover:bg-white/5"
        }`}
      >
        {busy ? "Saving…" : isNew ? "Mark completed" : "Reopen"}
      </button>
    </article>
  );
}

function Section({
  title,
  orders,
  onMove,
  busyId,
  emptyText,
}: {
  title: string;
  orders: Order[];
  onMove: (order: Order, to: "new" | "completed") => void;
  busyId: number | null;
  emptyText: string;
}) {
  return (
    <section>
      <h2 className="mb-3 flex items-center gap-2 text-sm font-semibold uppercase tracking-wide text-neutral-500">
        {title}
        <span className="rounded-full bg-black/5 px-2 py-0.5 text-xs tabular-nums dark:bg-white/10">
          {orders.length}
        </span>
      </h2>

      {orders.length === 0 ? (
        <p className="rounded-xl border border-dashed border-black/15 px-4 py-8 text-center text-sm text-neutral-500 dark:border-white/15">
          {emptyText}
        </p>
      ) : (
        <div className="space-y-4">
          {orders.map((order) => (
            <OrderCard
              key={order.id}
              order={order}
              onMove={onMove}
              busy={busyId === order.id}
            />
          ))}
        </div>
      )}
    </section>
  );
}

export default function OrdersPage() {
  const [orders, setOrders] = useState<Order[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busyId, setBusyId] = useState<number | null>(null);

  useEffect(() => {
    let active = true;

    // One request for both sections; splitting happens client-side so the two
    // lists can never be read at different moments.
    //
    // Written as a promise chain rather than `void loadAsync()` so that every
    // setState is plainly inside a callback — React Compiler's
    // set-state-in-effect rule rejects the latter.
    getOrders()
      .then((data) => {
        if (!active) return;
        setOrders(data);
        setError(null);
      })
      .catch((err) => {
        if (!active) return;
        setError(err instanceof ApiError ? err.message : "Could not load orders.");
      });

    return () => {
      active = false;
    };
  }, []);

  async function move(order: Order, to: "new" | "completed") {
    setBusyId(order.id);
    try {
      const updated = await setOrderStatus(order.id, to);
      setOrders((prev) =>
        (prev ?? []).map((o) => (o.id === updated.id ? updated : o)),
      );
      setError(null);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Could not update the order.");
    } finally {
      setBusyId(null);
    }
  }

  return (
    <>
      <PageHeader
        title="Orders"
        subtitle="Incoming orders from WhatsApp, and everything already served."
      />

      {error && (
        <p
          role="alert"
          className="mb-6 rounded-lg border border-red-500/30 bg-red-500/10 px-3 py-2 text-sm text-red-700 dark:text-red-300"
        >
          {error}
        </p>
      )}

      {orders === null ? (
        <p className="text-sm text-neutral-500">Loading orders…</p>
      ) : (
        <div className="grid gap-8 lg:grid-cols-2">
          <Section
            title="New orders"
            orders={orders.filter((o) => o.status === "new")}
            onMove={move}
            busyId={busyId}
            emptyText="Nothing waiting. New WhatsApp orders land here."
          />
          <Section
            title="Completed orders"
            orders={orders.filter((o) => o.status === "completed")}
            onMove={move}
            busyId={busyId}
            emptyText="No completed orders yet."
          />
        </div>
      )}
    </>
  );
}
