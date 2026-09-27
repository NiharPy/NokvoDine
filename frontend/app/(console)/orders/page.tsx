"use client";

import { useState } from "react";

import { PageHeader } from "@/components/PageHeader";
import {
  ApiError,
  ORDER_ADVANCE_LABELS,
  TAKEAWAY_ADVANCE_LABELS,
  ORDER_LIFECYCLE,
  ORDER_STATUS_LABELS,
  isCancellable,
  mintRiderLink,
  nextStatus,
  setOrderStatus,
  type Delivery,
  type DeliveryStatus,
  type Order,
  type OrderStatus,
  type RejectionReason,
  type RiderLink,
  type RunStatus,
} from "@/lib/api";
import { useLiveOrders } from "@/lib/console/useLiveOrders";
import { formatPaise, timeAgo } from "@/lib/money";

/**
 * A board with one column per lifecycle stage, advanced by a single button.
 *
 * It replaces a two-state toggle whose second state was a "Reopen" button
 * sending `completed -> new` — a transition `OrderService._ALLOWED` has always
 * refused, so the button could only ever have failed. The advance action now
 * comes from `nextStatus()`, which mirrors the backend's `LIFECYCLE`, so the UI
 * cannot offer a move the service will reject. A test on the backend side
 * (`tests/orders/test_lifecycle_states.py`) asserts the two agree.
 */

function StatusPill({ status }: { status: OrderStatus }) {
  const tone: Record<OrderStatus, string> = {
    new: "border-blue-500/40 bg-blue-500/10 text-blue-700 dark:text-blue-300",
    preparing:
      "border-amber-500/40 bg-amber-500/10 text-amber-700 dark:text-amber-300",
    ready:
      "border-teal-500/40 bg-teal-500/10 text-teal-700 dark:text-teal-300",
    out_for_delivery:
      "border-violet-500/40 bg-violet-500/10 text-violet-700 dark:text-violet-300",
    completed:
      "border-emerald-500/40 bg-emerald-500/10 text-emerald-700 dark:text-emerald-300",
    cancelled:
      "border-neutral-500/40 bg-neutral-500/10 text-neutral-600 dark:text-neutral-400",
  };
  return (
    <span className={`rounded-full border px-2 py-0.5 text-xs ${tone[status]}`}>
      {ORDER_STATUS_LABELS[status]}
    </span>
  );
}

const COURIER_LABELS: Record<DeliveryStatus, string> = {
  pending: "Finding a courier",
  quoted: "Finding a courier",
  booked: "Courier booked",
  assigned: "Driver on the way to you",
  picked_up: "Picked up",
  delivered: "Delivered",
  cancelled: "Courier cancelled",
  failed: "No courier",
};

/**
 * The courier for one order.
 *
 * ⚠️ THE TRACKING LINK IS HERE AND NOT ON THE DINER'S PHONE, deliberately. A
 * courier is assigned hours after the diner last typed anything, and outside
 * Meta's 24-hour customer-service window a free-form message is never
 * attempted — so the restaurant reads this out until an approved template
 * exists. That is a Meta review cycle, not a code change.
 *
 * `failed` is shown as loudly as the rest, because a delivery nobody can carry
 * is a decision waiting for a human: the food is still cooking and the order is
 * deliberately untouched.
 */
function CourierRow({ delivery }: { delivery: Delivery }) {
  const failed = delivery.status === "failed" || delivery.status === "cancelled";

  return (
    <div
      className={`mt-3 rounded-lg border px-3 py-2 text-sm ${
        failed
          ? "border-red-500/30 bg-red-500/5 text-red-700 dark:text-red-400"
          : "border-black/10 bg-black/[0.02] dark:border-white/10 dark:bg-white/[0.03]"
      }`}
    >
      <div className="flex flex-wrap items-baseline justify-between gap-x-3 gap-y-1">
        <span className="font-medium">
          {COURIER_LABELS[delivery.status]}
          {delivery.courier_name && (
            <span className="font-normal text-neutral-500">
              {" "}
              · {delivery.courier_name}
            </span>
          )}
        </span>
        {delivery.tracking_url && (
          <a
            href={delivery.tracking_url}
            target="_blank"
            rel="noreferrer"
            className="underline underline-offset-2 hover:no-underline"
          >
            Track
          </a>
        )}
      </div>

      {delivery.courier_phone && (
        <a
          href={`tel:${delivery.courier_phone}`}
          className="mt-0.5 block text-neutral-500 underline underline-offset-2 hover:no-underline"
        >
          {delivery.courier_phone}
        </a>
      )}

      {failed && delivery.last_error && (
        <p className="mt-1 text-xs opacity-80">
          {delivery.last_error}
          {delivery.attempts > 1 && ` · ${delivery.attempts} attempts`}
        </p>
      )}
    </div>
  );
}

const RUN_LABELS: Record<RunStatus, string> = {
  offered: "Waiting for the rider",
  started: "On the way",
  delivered: "Delivered",
  cancelled: "Cancelled",
};

/**
 * The restaurant's OWN rider on one order.
 *
 * ⚠️ NOT `CourierRow`, AND THE TWO ARE NEVER BOTH SHOWN. A self-delivery order
 * writes no courier row at all — nobody is quoted, nobody is booked — so these
 * are two components for two worlds rather than one with a flag in it.
 *
 * ⚠️ "SEND TO RIDER" IS NOT A CONVENIENCE, IT IS THE PATH THAT WORKS TODAY.
 * The link is meant to go out automatically from NOKVO's own number, but that
 * needs an approved template AND a production number — and what
 * `PLATFORM_PHONE_NUMBER_ID` points at is a Meta test number, which may only
 * message a handful of pre-registered recipients. Until that changes, this
 * button is how a kitchen gets the link onto its rider's phone: `wa.me` from
 * the restaurant's own WhatsApp, no template and no window involved.
 *
 * ⚠️ THE LINK CANNOT BE SHOWN TWICE. Only its HMAC is stored, so pressing this
 * mints a fresh link and kills the previous one. That is the intent — it is
 * pressed precisely because the first message did not arrive — and it is why
 * the button disappears once the rider has started.
 */
function RiderRow({ order }: { order: Order }) {
  const run = order.run;
  const [link, setLink] = useState<RiderLink | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  if (!run) return null;

  const waiting = run.status === "offered";
  const stalled = waiting && run.last_error !== null;

  async function mint() {
    setBusy(true);
    setError(null);
    try {
      setLink(await mintRiderLink(order.id));
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Could not make a link.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <div
      className={`mt-3 rounded-lg border px-3 py-2 text-sm ${
        stalled
          ? "border-red-500/30 bg-red-500/5 text-red-700 dark:text-red-400"
          : "border-black/10 bg-black/[0.02] dark:border-white/10 dark:bg-white/[0.03]"
      }`}
    >
      <div className="flex flex-wrap items-baseline justify-between gap-x-3 gap-y-1">
        <span className="font-medium">
          {RUN_LABELS[run.status]}
          {run.partner_name && (
            <span className="font-normal text-neutral-500">
              {" "}
              · {run.partner_name}
            </span>
          )}
        </span>
        {run.partner_phone && (
          <a
            href={`tel:+${run.partner_phone}`}
            className="text-neutral-500 underline underline-offset-2 hover:no-underline"
          >
            +{run.partner_phone}
          </a>
        )}
      </div>

      {/* Why a rider is sitting there untold. Shown verbatim — "SELF_DELIVERY_
          TEMPLATE is unset" is an instruction, not a diagnosis to paraphrase. */}
      {stalled && <p className="mt-1 text-xs opacity-80">{run.last_error}</p>}

      {waiting && !link && (
        <button
          onClick={mint}
          disabled={busy}
          className="mt-2 rounded-lg border border-black/15 px-3 py-1.5 text-sm transition hover:bg-black/5 disabled:opacity-50 dark:border-white/15 dark:hover:bg-white/5"
        >
          {busy
            ? "Making a link…"
            : run.notified_at
              ? "Send again"
              : "Send to rider"}
        </button>
      )}

      {link && (
        <div className="mt-2 flex flex-wrap items-center gap-2">
          {link.whatsapp_url && (
            <a
              href={link.whatsapp_url}
              target="_blank"
              rel="noreferrer"
              className="rounded-lg bg-emerald-600 px-3 py-1.5 text-sm font-medium text-white transition hover:bg-emerald-700"
            >
              Open WhatsApp
            </a>
          )}
          <button
            onClick={() => void navigator.clipboard?.writeText(link.url)}
            className="rounded-lg border border-black/15 px-3 py-1.5 text-sm transition hover:bg-black/5 dark:border-white/15 dark:hover:bg-white/5"
          >
            Copy link
          </button>
          <span className="text-xs text-neutral-500">
            This link replaces any earlier one.
          </span>
        </div>
      )}

      {error && (
        <p role="alert" className="mt-1 text-xs text-red-700 dark:text-red-300">
          {error}
        </p>
      )}
    </div>
  );
}

/**
 * The five reasons the API will accept, in the order a kitchen reaches for
 * them.
 *
 * ⚠️ LABELS ONLY, NOT THE DINER'S WORDING. `REJECTION_WORDING` in
 * `app/models/order.py` owns the sentence the diner receives, and copying
 * those sentences here would give one message two sources that drift apart.
 * These are what the OWNER picks from; what the DINER reads is decided there.
 */
const REJECTION_REASONS: { reason: RejectionReason; label: string }[] = [
  { reason: "out_of_stock", label: "Run out of something" },
  { reason: "too_busy", label: "Kitchen is too busy" },
  { reason: "closing", label: "Closing for the day" },
  { reason: "cannot_deliver", label: "Can’t deliver to that address" },
  { reason: "other", label: "Something else" },
];

function OrderCard({
  order,
  onMove,
  busy,
}: {
  order: Order;
  onMove: (order: Order, to: OrderStatus, reason?: RejectionReason) => void;
  busy: boolean;
}) {
  const takeaway = order.fulfilment_mode === "takeaway";
  // ⚠️ THE MODE GOES IN, BECAUSE A COLLECTION SKIPS `out_for_delivery`. Without
  // it the counter is asked to "Send out" a bag somebody is standing there to
  // collect, and then to "Mark delivered" it.
  const advance = nextStatus(order.status, order.fulfilment_mode);
  // Armed, not fired. Rejecting is irreversible and refunds a paid order, so
  // the first tap asks why rather than doing it.
  const [rejecting, setRejecting] = useState(false);

  return (
    <article className="rounded-xl border border-black/10 bg-white p-4 dark:border-white/10 dark:bg-neutral-900">
      <div className="flex flex-wrap items-baseline justify-between gap-2">
        <div>
          <h3 className="font-mono text-sm font-semibold">{order.code}</h3>
          <p className="mt-0.5 text-sm text-neutral-500">
            {order.diner_name ?? order.diner_wa_id} · {timeAgo(order.created_at)}
          </p>
        </div>
        <div className="flex items-center gap-1.5">
          {/* ⚠️ A COLLECTION LOOKS EXACTLY LIKE A DELIVERY WITHOUT THIS. The
              only other tell is an ABSENT address line, and an absence is not
              a signal — a delivery nobody could geocode shows the same gap. */}
          {order.fulfilment_mode === "takeaway" && (
            <span className="rounded-full border border-sky-500/40 bg-sky-500/10 px-2 py-0.5 text-xs font-medium text-sky-700 dark:text-sky-400">
              Takeaway
            </span>
          )}
          {order.is_demo && (
            <span className="rounded-full border border-amber-500/40 bg-amber-500/10 px-2 py-0.5 text-xs text-amber-700 dark:text-amber-400">
              demo
            </span>
          )}
          {order.status === "cancelled" && <StatusPill status={order.status} />}
        </div>
      </div>

      {/* Where it goes, directly under who it is for — this is the line a
          rider gets read out, so it sits above the food rather than below the
          bill where it would be scrolled past. */}
      {order.fulfilment_mode === "takeaway" ? (
        <p className="mt-3 border-t border-black/5 pt-3 text-sm text-neutral-700 dark:border-white/5 dark:text-neutral-300">
          <span className="text-neutral-500">Customer collects</span>
        </p>
      ) : order.delivery_address_text && (
        <p className="mt-3 border-t border-black/5 pt-3 text-sm text-neutral-700 dark:border-white/5 dark:text-neutral-300">
          <span className="text-neutral-500">Deliver to </span>
          {order.delivery_address_text}
          {order.delivery_address?.landmark && (
            <span className="text-neutral-500">
              {" "}
              · near {order.delivery_address.landmark}
            </span>
          )}
        </p>
      )}

      {/* The courier, under the address it is going to. Only rendered when one
          was asked for — a restaurant with no courier connected sees nothing
          here rather than an empty row. */}
      {order.delivery && <CourierRow delivery={order.delivery} />}

      {/* The restaurant's own rider, where a courier would be. Never both.

          ⚠️ SUPPRESSED AT THE CALL SITE FOR A COLLECTION, NOT BY A FLAG INSIDE
          `RiderRow`. Its own comment sets the precedent — courier and rider are
          "two components for two worlds rather than one with a flag in it", and
          a collection is a third world with nobody in it. The server no longer
          writes a run for these orders either, so this is the second of two
          locks rather than the only one. */}
      {order.fulfilment_mode !== "takeaway" && <RiderRow order={order} />}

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

      {advance && (
        <button
          onClick={() => onMove(order, advance)}
          disabled={busy}
          className="mt-4 w-full rounded-lg bg-neutral-900 px-3 py-2 text-sm font-medium text-white transition hover:bg-neutral-700 disabled:opacity-50 dark:bg-white dark:text-neutral-900 dark:hover:bg-neutral-200"
        >
          {busy
            ? "Saving…"
            : ((takeaway ? TAKEAWAY_ADVANCE_LABELS : ORDER_ADVANCE_LABELS)[
                order.status
              ] ?? "Advance")}
        </button>
      )}

      {isCancellable(order.status) &&
        (rejecting ? (
          <div className="mt-2 rounded-lg border border-black/15 p-2 dark:border-white/15">
            <p className="px-1 pb-2 text-xs text-neutral-500">
              Why? The diner is told, in their own message.
            </p>
            <div className="space-y-1">
              {/* ⚠️ "Can't deliver to that address" IS NONSENSE ON A
                  COLLECTION, and the reason reaches the DINER verbatim — the
                  whole argument for a fixed list rather than free text. */}
              {REJECTION_REASONS.filter(
                ({ reason }) => !takeaway || reason !== "cannot_deliver",
              ).map(({ reason, label }) => (
                <button
                  key={reason}
                  onClick={() => {
                    setRejecting(false);
                    onMove(order, "cancelled", reason);
                  }}
                  disabled={busy}
                  className="w-full rounded-md px-2 py-1.5 text-left text-sm text-neutral-700 transition hover:bg-black/5 disabled:opacity-50 dark:text-neutral-300 dark:hover:bg-white/5"
                >
                  {label}
                </button>
              ))}
            </div>
            <button
              onClick={() => setRejecting(false)}
              disabled={busy}
              className="mt-1 w-full rounded-md px-2 py-1.5 text-sm font-medium transition hover:bg-black/5 disabled:opacity-50 dark:hover:bg-white/5"
            >
              Keep the order
            </button>
          </div>
        ) : (
          <button
            onClick={() => setRejecting(true)}
            disabled={busy}
            className="mt-2 w-full rounded-lg border border-black/15 px-3 py-2 text-sm text-neutral-600 transition hover:bg-black/5 disabled:opacity-50 dark:border-white/15 dark:text-neutral-400 dark:hover:bg-white/5"
          >
            Can&rsquo;t fulfil this
          </button>
        ))}
    </article>
  );
}

function Column({
  status,
  orders,
  onMove,
  busyId,
  emptyText,
}: {
  status: OrderStatus;
  orders: Order[];
  onMove: (order: Order, to: OrderStatus, reason?: RejectionReason) => void;
  busyId: number | null;
  emptyText: string;
}) {
  return (
    <section>
      <h2 className="mb-3 flex items-center gap-2 text-sm font-semibold uppercase tracking-wide text-neutral-500">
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
  const { orders, error: liveError, replace, refresh } = useLiveOrders();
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

  const cancelled = (orders ?? []).filter((o) => o.status === "cancelled");

  return (
    <>
      <PageHeader
        title="Orders"
        subtitle="Incoming orders from WhatsApp, through the kitchen, to the door."
      />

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
              visible so nothing is hidden — only deferred. */}
          <div
            role="tablist"
            aria-label="Order stage"
            className="mb-5 flex gap-1 overflow-x-auto [scrollbar-width:none] lg:hidden [&::-webkit-scrollbar]:hidden"
          >
            {ORDER_LIFECYCLE.map((status) => {
              const count = orders.filter((o) => o.status === status).length;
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
                    {count}
                  </span>
                </button>
              );
            })}
          </div>

          {/* ⚠️ ONE RENDER PATH, HIDDEN BY CSS — not two. Rendering a phone
              board and a desktop board separately would put every order card in
              the DOM twice, and the two would drift the first time one of them
              was edited. */}
          <div className="grid gap-8 lg:grid-cols-2 xl:grid-cols-5">
            {ORDER_LIFECYCLE.map((status) => (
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
                />
              </div>
            ))}
          </div>

          {/* Cancelled sits outside the board: it is an exit, not a stage, and
              giving it a column would imply orders flow into it as a matter of
              course. Hidden entirely when empty. */}
          {cancelled.length > 0 && (
            <div className="mt-10 border-t border-black/10 pt-8 dark:border-white/10">
              <Column
                status="cancelled"
                orders={cancelled}
                onMove={move}
                busyId={busyId}
                emptyText={EMPTY_TEXT.cancelled}
              />
            </div>
          )}
        </>
      )}
    </>
  );
}
