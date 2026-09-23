"use client";

import type { OrderStatus } from "@/lib/api";

/**
 * How far along the order is, as five stops rather than one sentence.
 *
 * ⚠️ IT ANSWERS THE QUESTION THE STATUS LINE CANNOT: "how much longer". A
 * diner told "being cooked now" knows what is happening but not where that sits
 * in the sequence — whether it is the second of five steps or the fourth. The
 * words stay; this is what turns them into a position.
 *
 * ⚠️ THE WORDS HERE ARE SHORT LABELS, NOT `status_label`. The server's wording
 * is a full sentence for a diner reading it alone ("ready, waiting to be picked
 * up"); that is right where it is used and far too long under a dot. These are
 * deliberately a second, terser register for the same states — which is why the
 * mapping is spelled out below rather than derived.
 */

const STOPS: Array<{ status: OrderStatus; label: string }> = [
  { status: "new", label: "Received" },
  { status: "preparing", label: "Cooking" },
  { status: "ready", label: "Ready" },
  { status: "out_for_delivery", label: "On the way" },
  { status: "completed", label: "Delivered" },
];

export function Progress({ status }: { status: OrderStatus }) {
  // A cancellation is not a point on this line. It did not reach step five and
  // it is not sitting between two others, so drawing it anywhere on the rail is
  // the kind of small lie a progress bar tells very convincingly. The page says
  // so in words instead.
  if (status === "cancelled") return null;

  const reached = STOPS.findIndex((stop) => stop.status === status);
  // A status this component does not know is a status it must not guess about.
  // `pending_payment` reaches the diner's page only in the moment before a
  // payment settles, and it is not a step in the kitchen's path — see the
  // enum's own note in `backend/app/models/order.py`.
  if (reached < 0) return null;

  return (
    <ol className="track-rail" aria-label="Order progress">
      {STOPS.map((stop, index) => {
        const state =
          index < reached ? "done" : index === reached ? "now" : "todo";
        return (
          <li key={stop.status} className={`track-stop is-${state}`}>
            <span className="track-stop-mark" aria-hidden="true">
              {state === "now" && <span className="track-stop-pulse" />}
            </span>
            <span className="track-stop-label">{stop.label}</span>
            <span className="sr-only">
              {state === "done"
                ? " — done"
                : state === "now"
                  ? " — happening now"
                  : " — still to come"}
            </span>
          </li>
        );
      })}
    </ol>
  );
}
