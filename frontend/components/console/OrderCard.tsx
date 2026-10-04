"use client";

import { useState } from "react";

import {
  ApiError,
  ORDER_ADVANCE_LABELS,
  DINE_IN_ADVANCE_LABELS,
  TAKEAWAY_ADVANCE_LABELS,
  isCancellable,
  mintRiderLink,
  nextStatus,
  statusLabel,
  type Delivery,
  type DeliveryStatus,
  type FulfilmentMode,
  type Order,
  type OrderStatus,
  type RejectionReason,
  type RiderLink,
  type RunStatus,
} from "@/lib/api";
import { TONE_EDGE, TONE_PILL, urgency, type Timings } from "@/lib/console/urgency";
import { formatPaise, timeAgo } from "@/lib/money";

/**
 * One order, as a thing a kitchen acts on.
 *
 * ⚠️ **LIFTED OUT OF `orders/page.tsx` WHOLE, NOT REWRITTEN.** The card, the
 * courier row, the rider row and the rejection list carry a dozen decisions
 * apiece — why the tracking link is here and not on the diner's phone, why
 * "send to rider" exists at all, why the reason list is fixed and why
 * `cannot_deliver` is filtered out of it for a collection. Rewriting them for a
 * new page would have quietly dropped the lot. The page that used to hold this
 * was 662 lines; the board and the completed tab now share one card.
 *
 * What DID change is the hierarchy. See `OrderCard`.
 */

/** The stage as a word, for surfaces that show a status instead of acting on
 *  one. ⚠️ EXPORTED SO THE COMPLETED TAB DOES NOT GROW A SECOND TONE MAP —
 *  two maps for six statuses is how `completed` ends up green on one screen
 *  and grey on another.
 *
 *  ⚠️ THE MODE GOES IN, BECAUSE NOBODY DELIVERED A COLLECTION. Defaulted, so a
 *  caller holding only a status still renders — but every caller that has an
 *  order should pass it. See `statusLabel`. */
export function StatusPill({
  status,
  mode = "delivery",
}: {
  status: OrderStatus;
  mode?: FulfilmentMode;
}) {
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
      {statusLabel(status, mode)}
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

/**
 * The label for one reason, for a surface that is REPORTING a rejection rather
 * than choosing it. Derived from the list above so the two cannot drift.
 *
 * ⚠️ **TAKES A `string`, NOT A `RejectionReason`, AND THE FALLTHROUGH IS THE
 * WHOLE FUNCTION.** `orders.cancellation_reason` is free text — the SLA sweeper
 * writes sentences into it — and typing this parameter as the enum is what took
 * the board down with a 500. Anything outside the five is passed through as
 * written, which is safe because those values are already sentences meant for a
 * human to read.
 */
export function rejectionLabel(reason: string): string {
  return (
    REJECTION_REASONS.find((entry) => entry.reason === reason)?.label ?? reason
  );
}

/**
 * ⚠️ **THE CLOCK IS THE HEADLINE NOW, AND THAT IS THE WHOLE CHANGE.** Every
 * fact on this card used to be the same weight: the age sat in grey beside the
 * diner's name, so the one number that decides which order to touch next was
 * the hardest thing on the card to find. It is now the second element of the
 * top line, in a pill that changes colour, with the left edge of the card
 * carrying the same tone so a column can be triaged without reading a word.
 *
 * ⚠️ AND THE TONE IS THE URGENCY, NEVER THE STAGE. The stage is already the
 * column; a card coloured by it would say "new" three times and "late" nowhere.
 * See `lib/console/urgency.ts` for where the thresholds come from — the server,
 * not a designer.
 *
 * `arrived` is the order that just rang the alarm (`useLiveOrders().arrived`).
 * A ring rather than a colour, because the alarm is about NOTICING and the tone
 * is about TIME — an order can be both, and it can be neither.
 */
export function OrderCard({
  order,
  onMove,
  busy,
  timings,
  arrived = false,
}: {
  order: Order;
  onMove: (order: Order, to: OrderStatus, reason?: RejectionReason) => void;
  busy: boolean;
  timings: Timings | null;
  arrived?: boolean;
}) {
  const takeaway = order.fulfilment_mode === "takeaway";
  const dineIn = order.fulfilment_mode === "dine_in";
  // ⚠️ **"NOBODY IS DELIVERING THIS" IS TRUE OF TWO MODES SINCE §190**, and
  // every rider control below keys off that rather than off `takeaway`. A
  // dispatch row on a round for table 7 asks a kitchen to send a rider to a
  // diner sitting in the room.
  const noRider = takeaway || dineIn;
  // ⚠️ THE MODE GOES IN, BECAUSE A COLLECTION SKIPS `out_for_delivery`. Without
  // it the counter is asked to "Send out" a bag somebody is standing there to
  // collect, and then to "Mark delivered" it.
  const advance = nextStatus(order.status, order.fulfilment_mode);
  // Armed, not fired. Rejecting is irreversible and refunds a paid order, so
  // the first tap asks why rather than doing it.
  const [rejecting, setRejecting] = useState(false);
  const clock = urgency(order, timings);

  return (
    <article
      className={`rounded-xl border border-l-2 border-black/10 bg-white p-4 transition dark:border-white/10 dark:bg-neutral-900 ${
        TONE_EDGE[clock.tone]
      } ${arrived ? "ring-2 ring-emerald-500/60" : ""}`}
    >
      <div className="flex flex-wrap items-center justify-between gap-x-3 gap-y-1">
        <h3 className="font-mono text-base font-semibold tracking-tight">
          {order.code}
        </h3>
        <span
          className={`rounded-full border px-2 py-0.5 text-sm font-medium tabular-nums ${
            TONE_PILL[clock.tone]
          }`}
          // The pill says "12m"; the reason it is amber is the note beside it,
          // and a title carries it for anyone reading with a screen reader
          // before the note has been reached.
          title={clock.note ? `${clock.label} — ${clock.note}` : clock.label}
        >
          {clock.label}
        </span>
      </div>

      {/* ⚠️ THE ONE SENTENCE THE SERVER IS ABOUT TO ACT ON. `app/orders/sla.py`
          cancels an unaccepted order by itself, and until now the board gave a
          kitchen no way to see that coming — an order simply vanished and the
          diner had already been told it was late. */}
      {clock.note && (
        <p
          className={`mt-1 text-sm font-medium ${
            clock.tone === "late"
              ? "text-red-700 dark:text-red-300"
              : "text-amber-700 dark:text-amber-300"
          }`}
        >
          {clock.note}
        </p>
      )}

      <div className="mt-1 flex flex-wrap items-center gap-x-2 gap-y-1 text-sm text-neutral-500">
        <span>{order.diner_name ?? order.diner_wa_id}</span>
        <span aria-hidden>·</span>
        <span>{timeAgo(order.created_at)}</span>
        {/* ⚠️ A COLLECTION LOOKS EXACTLY LIKE A DELIVERY WITHOUT THIS. The
            only other tell is an ABSENT address line, and an absence is not
            a signal — a delivery nobody could geocode shows the same gap. */}
        {takeaway && (
          <span className="rounded-full border border-sky-500/40 bg-sky-500/10 px-2 py-0.5 text-xs font-medium text-sky-700 dark:text-sky-400">
            Takeaway
          </span>
        )}
        {/* ⚠️ THE TABLE, NOT THE WORD "DINE-IN". A badge saying which mode this
            is tells a kitchen nothing it can act on; the table number is the
            whole instruction — it is where the plate goes. */}
        {dineIn && (
          <span className="rounded-full border border-violet-500/40 bg-violet-500/10 px-2 py-0.5 text-xs font-medium text-violet-700 dark:text-violet-400">
            {order.table_label ?? "Dine-in"}
          </span>
        )}
        {order.is_demo && (
          <span className="rounded-full border border-amber-500/40 bg-amber-500/10 px-2 py-0.5 text-xs text-amber-700 dark:text-amber-400">
            demo
          </span>
        )}
      </div>

      {/* Where it goes, directly under who it is for — this is the line a
          rider gets read out, so it sits above the food rather than below the
          bill where it would be scrolled past. */}
      {dineIn ? (
        <p className="mt-3 border-t border-black/5 pt-3 text-sm text-neutral-700 dark:border-white/5 dark:text-neutral-300">
          <span className="text-neutral-500">Serve at </span>
          {order.table_label ?? "the table"}
        </p>
      ) : takeaway ? (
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
      {!noRider && <RiderRow order={order} />}

      <ul className="mt-4 space-y-1.5 border-t border-black/5 pt-3 text-sm dark:border-white/5">
        {order.items.map((item) => (
          <li key={item.id} className="flex justify-between gap-3">
            <span className="text-neutral-700 dark:text-neutral-300">
              {/* ⚠️ THE QUANTITY LEADS, BECAUSE IT IS WHAT IS COOKED WRONG.
                  Trailing "×2" after a dish name is read after the name and
                  missed under pressure; "2 × " is read before it. */}
              {item.qty > 1 && (
                <span className="font-semibold tabular-nums">{item.qty} × </span>
              )}
              {item.name}
              {item.spice && (
                <span className="text-neutral-500"> ({item.spice})</span>
              )}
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
          className="mt-4 w-full rounded-lg bg-neutral-900 px-3 py-2.5 text-sm font-semibold text-white transition hover:bg-neutral-700 disabled:opacity-50 dark:bg-white dark:text-neutral-900 dark:hover:bg-neutral-200"
        >
          {busy
            ? "Saving…"
            : ((dineIn
                ? DINE_IN_ADVANCE_LABELS
                : takeaway
                  ? TAKEAWAY_ADVANCE_LABELS
                  : ORDER_ADVANCE_LABELS)[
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
                ({ reason }) => !noRider || reason !== "cannot_deliver",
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
          /* ⚠️ DEMOTED TO TEXT, NOT REMOVED. It sat in a bordered button the
             same size and shape as "Start cooking", so the destructive action
             and the routine one were equally easy to hit with a thumb on a
             phone in a kitchen. It is still one tap — and that tap still only
             ARMS the thing. */
          <button
            onClick={() => setRejecting(true)}
            disabled={busy}
            className="mt-2 w-full rounded-lg px-3 py-2 text-sm text-neutral-500 underline-offset-4 transition hover:bg-black/5 hover:underline disabled:opacity-50 dark:text-neutral-400 dark:hover:bg-white/5"
          >
            Can&rsquo;t fulfil this
          </button>
        ))}
    </article>
  );
}
