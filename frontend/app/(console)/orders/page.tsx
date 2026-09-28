"use client";

import { useEffect, useState } from "react";

import { OrderCard } from "@/components/console/OrderCard";
import { OrdersTabs } from "@/components/console/OrdersTabs";
import { PageHeader } from "@/components/PageHeader";
import {
  ApiError,
  BOARD_STAGES,
  ORDER_STATUS_LABELS,
  getDeliverySettings,
  setOrderStatus,
  type Order,
  type OrderStatus,
  type RejectionReason,
} from "@/lib/api";
import { useLiveOrders } from "@/lib/console/useLiveOrders";
import {
  TONE_DOT,
  worstTone,
  type Timings,
} from "@/lib/console/urgency";

/**
 * A board with one column per stage a kitchen still has work to do in, advanced
 * by a single button.
 *
 * It replaces a two-state toggle whose second state was a "Reopen" button
 * sending `completed -> new` — a transition `OrderService._ALLOWED` has always
 * refused, so the button could only ever have failed. The advance action now
 * comes from `nextStatus()`, which mirrors the backend's `LIFECYCLE`, so the UI
 * cannot offer a move the service will reject. A test on the backend side
 * (`tests/orders/test_lifecycle_states.py`) asserts the two agree.
 *
 * ⚠️ **`completed` IS NO LONGER A COLUMN, AND NEITHER IS `cancelled`.** The
 * commit that made this board usable on a phone said what was wrong with that:
 * "during service an operator scrolled past FINISHED orders to reach the ones
 * waiting on them." It fixed the stacking and left the cause — a fifth of the
 * board, and one of five phone tabs, spent on work nobody has to do. Both live
 * at `/orders/completed` now. What is on this screen is what somebody still has
 * to touch.
 *
 * The card, the courier row, the rider row and the rejection list moved to
 * `components/console/OrderCard.tsx` unchanged, so the archive can render an
 * order without a second implementation of one.
 */

function Column({
  status,
  orders,
  onMove,
  busyId,
  emptyText,
  timings,
  arrived,
}: {
  status: OrderStatus;
  orders: Order[];
  onMove: (order: Order, to: OrderStatus, reason?: RejectionReason) => void;
  busyId: number | null;
  emptyText: string;
  timings: Timings | null;
  arrived: Set<number>;
}) {
  return (
    <section>
      <h2 className="mb-3 flex items-center gap-2 text-sm font-semibold uppercase tracking-wide text-neutral-500">
        {/* ⚠️ THE DOT IS THE COLUMN'S WORST CARD, AND IT IS HERE FOR THE
            DESKTOP BOARD. The phone switcher answers "where is the work" with
            counts, one stage at a time. On a wide screen every count is visible
            at once and not one of them says which column is on fire. */}
        <span
          className={`h-2 w-2 shrink-0 rounded-full ${TONE_DOT[worstTone(orders, timings)]}`}
          aria-hidden
        />
        {ORDER_STATUS_LABELS[status]}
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
              timings={timings}
              arrived={arrived.has(order.id)}
            />
          ))}
        </div>
      )}
    </section>
  );
}

const EMPTY_TEXT: Record<OrderStatus, string> = {
  new: "Nothing waiting. New WhatsApp orders land here.",
  preparing: "Nothing being cooked.",
  ready: "Nothing waiting for a rider.",
  out_for_delivery: "Nothing on the road.",
  completed: "No completed orders yet.",
  cancelled: "No cancelled orders.",
};

export default function OrdersPage() {
  // ⚠️ THE BOARD USED TO LOAD ONCE AND NEVER AGAIN. An order placed while
  // somebody was looking straight at this screen did not appear until they
  // reloaded the page — see `lib/console/useLiveOrders.tsx`, which now polls
  // for the whole console so the alarm has something true to announce.
  const { orders, error: liveError, arrived, replace, refresh } = useLiveOrders();
  // ⚠️ TWO ERROR CHANNELS, AND THE ACTION'S WINS. A poll failing every five
  // seconds must not overwrite "that order could not be rejected" before the
  // operator has read it — the poll recovers by itself, the action does not.
  const [actionError, setActionError] = useState<string | null>(null);
  const error = actionError ?? liveError;
  const [busyId, setBusyId] = useState<number | null>(null);
  // ⚠️ `new` RATHER THAN "the first stage with something in it". A stage that
  // moves under the operator between renders is worse than an empty one: the
  // counts above say where the work is, and a board that reorders itself while
  // somebody is tapping is how the wrong order gets advanced.
  const [stage, setStage] = useState<OrderStatus>("new");

  // ⚠️ READ ONCE, NOT POLLED, AND NOT FATAL. These are the two numbers the
  // clocks on the cards are measured against — how long this kitchen says it
  // needs, and how long the server will let an order sit unaccepted before
  // cancelling it (`app/orders/sla.py`). They change monthly at most, so they
  // have no business on a five-second interval; and if this read fails the
  // board still works, with clocks that show an age and claim nothing about it.
  const [timings, setTimings] = useState<Timings | null>(null);
  useEffect(() => {
    let active = true;
    getDeliverySettings()
      .then((settings) => {
        if (!active) return;
        setTimings({
          prep_time_minutes: settings.prep_time_minutes,
          acceptance_sla_minutes: settings.acceptance_sla_minutes,
        });
      })
      .catch(() => {
        // Deliberately silent. A kitchen does not need to be told that a
        // countdown it has never seen is unavailable, and `actionError` is for
        // things somebody just tried to do.
      });
    return () => {
      active = false;
    };
  }, []);

  async function move(order: Order, to: OrderStatus, reason?: RejectionReason) {
    setBusyId(order.id);
    try {
      const updated = await setOrderStatus(order.id, to, reason);
      // Optimistic, then the poll confirms. Advancing an order also clears it
      // from the arrivals banner — pressing the button IS the acknowledgement.
      replace(updated);
      setActionError(null);
      void refresh();
    } catch (err) {
      setActionError(err instanceof ApiError ? err.message : "Could not update the order.");
    } finally {
      setBusyId(null);
    }
  }

  // The orders that just rang the alarm, as ids — so a card can show that it is
  // the one being shouted about without the board reading the banner's state.
  const justArrived = new Set(arrived.map((order) => order.id));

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

      {/* ⚠️ THE DELIVERY-WALLET BANNER WAS REMOVED HERE — README §145.
          It warned that an empty wallet meant "new orders won't be sent to a
          delivery partner until you top it up". There are no delivery partners
          any more, so every word of that is false, and it would have shown to
          every restaurant that ever had a wallet — a red banner announcing that
          orders are blocked when nothing is blocked at all.

          The balance itself is money owed back. Migration `c81f4a27e6d3`
          refuses to run while any wallet holds some, and staff settle it from
          the admin panel's WalletCard; nothing a kitchen sees on this board
          depends on it. */}

      {orders === null ? (
        <p className="text-sm text-neutral-500">Loading orders…</p>
      ) : (
        <>
          {/* ⚠️ **A FIVE-COLUMN BOARD DOES NOT DEGRADE TO ONE COLUMN, IT
              DEGRADES TO FIVE SCREENS.** Stacked, the phone view put New,
              Preparing, Ready, Out for delivery and Completed one after the
              other — so during service an operator scrolled past finished
              orders to reach the ones waiting on them. The board is a glance on
              a laptop and a scroll on a phone, and the phone is where a kitchen
              actually is.

              So: one stage at a time below `lg`, chosen here, with the counts
              visible so nothing is hidden — only deferred. Four stages now that
              finished orders have a tab of their own, which is one fewer thumb
              journey across the switcher. */}
          <div
            role="tablist"
            aria-label="Order stage"
            className="mb-5 flex gap-1 overflow-x-auto [scrollbar-width:none] lg:hidden [&::-webkit-scrollbar]:hidden"
          >
            {BOARD_STAGES.map((status) => {
              const inStage = orders.filter((o) => o.status === status);
              const active = status === stage;
              return (
                <button
                  key={status}
                  role="tab"
                  aria-selected={active}
                  onClick={() => setStage(status)}
                  className={`flex shrink-0 items-center gap-1.5 rounded-lg px-3 py-2 text-sm transition ${
                    active
                      ? "bg-neutral-900 font-medium text-white dark:bg-white dark:text-neutral-900"
                      : "text-neutral-500 hover:bg-black/[0.04] dark:text-neutral-400 dark:hover:bg-white/[0.06]"
                  }`}
                >
                  {/* The same dot the desktop column header carries, so a
                      switcher hiding three stages still says which one is
                      late. */}
                  <span
                    className={`h-1.5 w-1.5 shrink-0 rounded-full ${TONE_DOT[worstTone(inStage, timings)]}`}
                    aria-hidden
                  />
                  {ORDER_STATUS_LABELS[status]}
                  {/* ⚠️ THE COUNT IS THE WHOLE POINT OF NOT USING A DROPDOWN.
                      "Where is the work" has to be answerable without opening
                      anything, or the switcher just hides the board. */}
                  <span
                    className={`rounded-full px-1.5 text-xs tabular-nums ${
                      active
                        ? "bg-white/20 dark:bg-neutral-900/20"
                        : "bg-black/5 dark:bg-white/10"
                    }`}
                  >
                    {inStage.length}
                  </span>
                </button>
              );
            })}
          </div>

          {/* ⚠️ ONE RENDER PATH, HIDDEN BY CSS — not two. Rendering a phone
              board and a desktop board separately would put every order card in
              the DOM twice, and the two would drift the first time one of them
              was edited. */}
          <div className="grid gap-8 lg:grid-cols-2 xl:grid-cols-4">
            {BOARD_STAGES.map((status) => (
              <div
                key={status}
                className={status === stage ? undefined : "hidden lg:block"}
              >
                <Column
                  status={status}
                  orders={orders.filter((o) => o.status === status)}
                  onMove={move}
                  busyId={busyId}
                  emptyText={EMPTY_TEXT[status]}
                  timings={timings}
                  arrived={justArrived}
                />
              </div>
            ))}
          </div>
        </>
      )}
    </>
  );
}
