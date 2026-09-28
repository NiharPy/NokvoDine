"use client";

import { useState } from "react";

import { OrdersTabs } from "@/components/console/OrdersTabs";
import { StatusPill, rejectionLabel } from "@/components/console/OrderCard";
import { EmptyState, PageHeader } from "@/components/PageHeader";
import {
  isTerminal,
  type CancelledBy,
  type Order,
  type OrderStatus,
} from "@/lib/api";
import { useLiveOrders } from "@/lib/console/useLiveOrders";
import { formatPaise } from "@/lib/money";

/**
 * Finished orders — delivered, collected, cancelled and rejected alike.
 *
 * ⚠️ **THIS IS WHERE `completed` AND `cancelled` WENT, AND BOTH WERE IN THE
 * WRONG PLACE BEFORE.** `completed` was the fifth column of a board a kitchen
 * uses during service, so a fifth of the screen — and one of five phone tabs —
 * was spent on work nobody has to do. `cancelled` was worse off: it rendered in
 * an unlabelled section below the board whose own comment explained that it "is
 * an exit, not a stage", which was true and left it somewhere nobody looking for
 * a cancelled order would think to scroll.
 *
 * ⚠️ **NO BUTTONS ON THIS PAGE, AND THAT IS THE POINT.** Both statuses are
 * terminal — `OrderService._ALLOWED[completed]` and `[cancelled]` are the empty
 * set, "Nothing leaves a terminal state" — so there is no transition left to
 * offer. `app/api/orders.py`'s own header records a "Reopen" button that sent
 * `completed -> new` and could only ever have failed. This is a page to read.
 *
 * ⚠️ **AND IT READS THE SAME POLL THE BOARD DOES.** One source, one interval,
 * one truth: `LiveOrdersProvider` already holds every order the console knows
 * about, terminal ones included, so a second fetch here would be a second
 * answer to "how many orders were there today" that could disagree with the
 * tab count sitting directly above it.
 *
 * ⚠️ WHICH SETS THE WINDOW, AND IT IS STATED ON SCREEN RATHER THAN IMPLIED.
 * `getOrders()` sends no `limit`, so the server's default stands: the hundred
 * newest orders by `created_at`. For a kitchen doing fewer than that in a day
 * this is "today and some of yesterday", which is what closing out a day needs.
 * If volume ever passes it, the escape hatch is `getOrders` gaining a `limit`
 * and this page fetching `?status=completed&limit=200` once on mount — at the
 * cost of becoming a second source, which is why it is not done pre-emptively.
 */

type Filter = "all" | "completed" | "cancelled";

/** Who ended it, in words. ⚠️ `system` IS THE ONE THAT MATTERS MOST AND THE ONE
 *  NOTHING SURFACED: `app/orders/sla.py` cancels an order nobody ever accepted,
 *  and a restaurant seeing several of these is looking at the reason its diners
 *  are not coming back.
 *
 *  ⚠️ AND IT SAYS ONLY "Auto-cancelled", BECAUSE THERE ARE TWO KINDS. This read
 *  "Auto-cancelled — never accepted" and hard-coded one of them: the sweeper
 *  also cancels an order whose PAYMENT window closed, which is not the
 *  kitchen's fault and would have been reported as though it were. The stored
 *  sentence beside it says which, so the label no longer guesses. */
const ENDED_BY: Record<CancelledBy, string> = {
  diner: "Diner cancelled",
  restaurant: "You turned it down",
  system: "Auto-cancelled",
};

function endedBecause(order: Order): string | null {
  if (order.status !== "cancelled") return null;
  const who = order.cancelled_by ? ENDED_BY[order.cancelled_by] : "Cancelled";
  return order.cancellation_reason
    ? `${who} · ${rejectionLabel(order.cancellation_reason)}`
    : who;
}

/** The clock time it finished, falling back to when it arrived. A cancelled
 *  order has no `completed_at` — only the one status stamps it. */
function when(order: Order): string {
  const iso = order.completed_at ?? order.created_at;
  return new Date(iso).toLocaleTimeString([], {
    hour: "2-digit",
    minute: "2-digit",
  });
}

function Tally({ label, value }: { label: string; value: string }) {
  return (
    <div className="rounded-xl border border-black/10 bg-white px-4 py-3 dark:border-white/10 dark:bg-neutral-900">
      <dt className="text-xs uppercase tracking-wide text-neutral-500">{label}</dt>
      <dd className="mt-0.5 text-lg font-semibold tabular-nums">{value}</dd>
    </div>
  );
}

export default function CompletedOrdersPage() {
  const { orders, error } = useLiveOrders();
  const [filter, setFilter] = useState<Filter>("all");
  // One row open at a time. Same shape `SettlerTable` uses for its drill-down —
  // an accordion rather than a set, because the question is "what was in that
  // order" and it is asked about one order.
  const [open, setOpen] = useState<number | null>(null);

  const finished = (orders ?? []).filter((order) => isTerminal(order.status));
  const completed = finished.filter((order) => order.status === "completed");
  const cancelled = finished.filter((order) => order.status === "cancelled");

  const counts: Record<Filter, number> = {
    all: finished.length,
    completed: completed.length,
    cancelled: cancelled.length,
  };
  const chips: { key: Filter; label: string }[] = [
    { key: "all", label: "Everything" },
    { key: "completed", label: "Completed" },
    { key: "cancelled", label: "Cancelled" },
  ];

  const shown =
    filter === "all"
      ? finished
      : finished.filter((order) => order.status === (filter as OrderStatus));

  // ⚠️ COMPLETED ORDERS ONLY. A cancelled order's total is money that was
  // refunded or never taken, and adding it to a "taken" figure would overstate
  // a day's earnings on the one screen somebody reads to find out what they
  // earned.
  const taken = completed.reduce((sum, order) => sum + order.total_paise, 0);

  return (
    <>
      <PageHeader
        title="Orders"
        subtitle="Incoming orders from WhatsApp, through the kitchen, to the door."
      />

      <OrdersTabs />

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
      ) : finished.length === 0 ? (
        <EmptyState title="Nothing finished yet">
          Delivered, collected and cancelled orders collect here, so the board
          next door only ever holds the ones somebody still has to touch.
        </EmptyState>
      ) : (
        <>
          <dl className="mb-6 grid grid-cols-2 gap-3 sm:grid-cols-3">
            <Tally label="Completed" value={String(completed.length)} />
            <Tally label="Taken" value={formatPaise(taken)} />
            <Tally label="Cancelled" value={String(cancelled.length)} />
          </dl>

          {/* Filters in one row above everything they filter. */}
          <div className="mb-4 flex flex-wrap items-center gap-2">
            {chips.map((chip) => {
              const active = filter === chip.key;
              return (
                <button
                  key={chip.key}
                  onClick={() => {
                    setFilter(chip.key);
                    // A row left open under a filter that no longer shows it is
                    // a panel that reappears on the wrong order.
                    setOpen(null);
                  }}
                  aria-pressed={active}
                  className={`flex items-center gap-1.5 rounded-full border px-3 py-1 text-sm transition ${
                    active
                      ? "border-neutral-900 bg-neutral-900 text-white dark:border-white dark:bg-white dark:text-neutral-900"
                      : "border-black/15 text-neutral-600 hover:border-black/30 dark:border-white/15 dark:text-neutral-400 dark:hover:border-white/30"
                  }`}
                >
                  {chip.label}
                  <span className="text-xs tabular-nums opacity-70">
                    {counts[chip.key]}
                  </span>
                </button>
              );
            })}
          </div>

          {shown.length === 0 ? (
            <EmptyState title="None of those">
              Nothing here matches that filter yet.
            </EmptyState>
          ) : (
            <div className="overflow-x-auto rounded-xl border border-black/10 dark:border-white/10">
              <table className="w-full text-sm">
                <thead>
                  <tr className="border-b border-black/10 text-left text-xs text-neutral-500 dark:border-white/10">
                    <th className="px-4 py-2 font-medium">Time</th>
                    <th className="px-4 py-2 font-medium">Order</th>
                    <th className="px-4 py-2 font-medium">How</th>
                    <th className="px-4 py-2 font-medium">Items</th>
                    <th className="px-4 py-2 text-right font-medium">Total</th>
                    <th className="px-4 py-2 font-medium">Outcome</th>
                  </tr>
                </thead>
                <tbody>
                  {shown.map((order) => {
                    const because = endedBecause(order);
                    const items = order.items.reduce((n, item) => n + item.qty, 0);
                    return [
                      <tr
                        key={order.id}
                        onClick={() => setOpen(open === order.id ? null : order.id)}
                        className="cursor-pointer border-b border-black/5 transition last:border-0 hover:bg-black/[0.02] dark:border-white/5 dark:hover:bg-white/[0.03]"
                      >
                        <td className="px-4 py-2.5 tabular-nums text-neutral-500">
                          {when(order)}
                        </td>
                        <td className="px-4 py-2.5 font-mono">{order.code}</td>
                        {/* ⚠️ THE MODE, NOT WHAT HAPPENED. This read
                            "Delivered" / "Collected" and said "Delivered" on
                            the row of an order that was cancelled before
                            anybody cooked it — a column claiming the opposite
                            of the one beside it. How it was MEANT to be handed
                            over is a fact about every order here; whether it
                            was is the Outcome column's job. */}
                        <td className="px-4 py-2.5 text-neutral-500">
                          {order.fulfilment_mode === "takeaway"
                            ? "Takeaway"
                            : "Delivery"}
                        </td>
                        <td className="px-4 py-2.5 tabular-nums text-neutral-500">
                          {items}
                        </td>
                        <td className="px-4 py-2.5 text-right tabular-nums">
                          {formatPaise(order.total_paise)}
                        </td>
                        <td className="px-4 py-2.5">
                          <div className="flex flex-wrap items-center gap-2">
                            <StatusPill status={order.status} mode={order.fulfilment_mode} />
                            {because && (
                              <span className="text-xs text-neutral-500">
                                {because}
                              </span>
                            )}
                          </div>
                        </td>
                      </tr>,
                      open === order.id && (
                        <tr
                          key={`${order.id}-items`}
                          className="border-b border-black/5 bg-black/[0.02] dark:border-white/5 dark:bg-white/[0.03]"
                        >
                          <td colSpan={6} className="px-4 py-3">
                            <ul className="space-y-1">
                              {order.items.map((item) => (
                                <li
                                  key={item.id}
                                  className="flex justify-between gap-3"
                                >
                                  <span className="text-neutral-700 dark:text-neutral-300">
                                    {item.qty > 1 && (
                                      <span className="font-semibold tabular-nums">
                                        {item.qty} ×{" "}
                                      </span>
                                    )}
                                    {item.name}
                                    {item.spice && (
                                      <span className="text-neutral-500">
                                        {" "}
                                        ({item.spice})
                                      </span>
                                    )}
                                  </span>
                                  <span className="tabular-nums text-neutral-500">
                                    {formatPaise(item.line_total_paise)}
                                  </span>
                                </li>
                              ))}
                            </ul>
                            {order.delivery_address_text && (
                              <p className="mt-2 text-xs text-neutral-500">
                                {order.delivery_address_text}
                              </p>
                            )}
                          </td>
                        </tr>
                      ),
                    ];
                  })}
                </tbody>
              </table>
            </div>
          )}

          <p className="mt-4 text-xs text-neutral-500">
            The most recent 100 orders. Older ones are kept — they are not shown
            here.
          </p>
        </>
      )}
    </>
  );
}
