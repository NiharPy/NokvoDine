"use client";

import { use, useCallback, useState } from "react";

import { STALE_AFTER_MS } from "@/components/track/LiveMap";
import { TrackMap } from "@/components/track/TrackMap";
import { Progress } from "@/components/track/Progress";
import { ApiError, leaveFeedback, type MapSize, type Tracking } from "@/lib/api";
import { ago, useNow, useTracking } from "@/lib/track/useTracking";

/**
 * The diner's tracking page, opened from the "Track your rider" button in their
 * WhatsApp Flow.
 *
 * ⚠️ WHY THIS IS A WEB PAGE AND NOT ANOTHER FLOW SCREEN. A WhatsApp Flow has no
 * map component, and every Flow in this codebase is static — baked at send time,
 * nothing fetched while it is open (`backend/app/chat/flow.py`). "Where is my
 * rider" is a live question with a visual answer, so it is answered where a map
 * can actually be drawn. The Flow keeps the parts it is good at: the order
 * summary, and the feedback form.
 *
 * ⚠️ THE RIDER'S POSITION IS NOT ALWAYS HERE, AND THAT IS THE SERVER'S RULE.
 * `rider_lat` is null before the trip starts and null again the moment it ends —
 * a named worker's location is shown to a customer for the length of the
 * delivery they agreed to and not a moment after. This page renders the absence;
 * it never fills it in from a stale value it happens to still be holding.
 *
 * ⚠️ AND IT IS LIVE RATHER THAN POLLED. The position arrives on a stream the
 * moment the rider's handset reports it (`useTracking` holds both transports
 * and argues why there are two), the marker glides to it instead of jumping,
 * and the map underneath is fetched once per neighbourhood rather than once per
 * update. What the diner sees is a rider moving; what the old page showed was a
 * screenshot being replaced every fifteen seconds.
 */

function rupees(paise: number): string {
  return `₹${(paise / 100).toLocaleString("en-IN", {
    minimumFractionDigits: 0,
    maximumFractionDigits: 2,
  })}`;
}

export default function TrackingPage({
  params,
}: {
  params: Promise<{ token: string }>;
}) {
  const { token } = use(params);

  const [size, setSize] = useState<MapSize | null>(null);
  const onResize = useCallback((next: MapSize) => setSize(next), []);

  const { order, connection, error, receivedAt, setOrder } = useTracking(token, size);
  const now = useNow();

  if (connection === "gone") {
    return (
      <Shell>
        <div className="track-card track-card-quiet">
          <h1 className="track-title">We can&rsquo;t find that order</h1>
          <p className="track-prose">
            Check the link, or message the restaurant on WhatsApp.
          </p>
        </div>
      </Shell>
    );
  }

  const settled =
    order?.status === "completed" || order?.status === "cancelled";
  const reportedAt = order?.rider_reported_at
    ? Date.parse(order.rider_reported_at)
    : null;
  const stale = reportedAt !== null && now - reportedAt > STALE_AFTER_MS;

  const riderVisible =
    order != null && order.rider_lat !== null && order.rider_lng !== null;
  // ⚠️ A COURIER HAS NO COORDINATES, so the card above cannot speak for one:
  // `riderVisible` is false for every aggregator delivery, and this page showed
  // them no rider at all. The provider's own page is the live answer, and the
  // rider's name is what can be said without one.
  const courierVisible =
    order != null &&
    !riderVisible &&
    (order.rider_name !== null || order.courier_tracking_url !== null);

  return (
    <Shell>
      <header className="track-head">
        <div className="track-head-line">
          <p className="track-kitchen">{order?.restaurant_name ?? " "}</p>
          {order && !settled && (
            <LiveChip connection={connection} receivedAt={receivedAt} now={now} />
          )}
        </div>
        <h1 className="track-title">
          {order ? sentence(order.status_label) : "Finding your order…"}
        </h1>
        {order && <p className="track-code">{order.code}</p>}
      </header>

      {order && <Progress status={order.status} />}

      {/* Rendered before the order arrives so it can measure itself — the frame
          the server picks depends on how much room there is, and asking for one
          without a size means asking twice. */}
      <div className="track-stage">
        <TrackMap token={token} order={order} now={now} onResize={onResize} />

        {riderVisible && order && (
          <div className={`track-rider-card${stale ? " is-stale" : ""}`}>
            <span className="track-rider-avatar" aria-hidden="true">
              {(order.rider_name ?? "R").charAt(0).toUpperCase()}
            </span>
            <div className="track-rider-words">
              <p className="track-rider-who">
                {order.rider_name ?? "Your rider"}{" "}
                <span className="track-rider-verb">
                  {stale ? "is on the way" : "is moving"}
                </span>
              </p>
              <p className="track-rider-detail">
                {order.rider_km_away !== null && (
                  <>
                    <strong className="tabular">{order.rider_km_away} km</strong> away
                    <span className="track-dot" aria-hidden="true" />
                  </>
                )}
                <span className={stale ? "track-warn" : undefined}>
                  {ago(order.rider_reported_at, now) ?? "position updating"}
                </span>
              </p>
            </div>
          </div>
        )}
      </div>

      {courierVisible && order && (
        <div className="track-card track-card-courier">
          <p className="track-prose">
            {order.rider_name
              ? `${order.rider_name} is on the way.`
              : `${order.courier_label ?? "A courier"} is bringing your order.`}
          </p>
          {order.courier_tracking_url && (
            <a
              href={order.courier_tracking_url}
              target="_blank"
              rel="noreferrer noopener"
              className="track-link"
            >
              Track live{order.courier_label ? ` with ${order.courier_label}` : ""}
              <span aria-hidden="true"> ↗</span>
            </a>
          )}
        </div>
      )}

      {order && (
        <dl className="track-facts">
          {order.address && (
            <div className="track-fact">
              <dt>Going to</dt>
              <dd>{order.address}</dd>
            </div>
          )}
          <div className="track-fact">
            <dt>Total</dt>
            <dd className="tabular">{rupees(order.total_paise)}</dd>
          </div>
        </dl>
      )}

      {order?.can_review && (
        <Feedback token={token} order={order} onSaved={setOrder} />
      )}

      {error && connection === "offline" && (
        <p role="alert" className="track-alert">
          {error}
        </p>
      )}
    </Shell>
  );
}

function sentence(text: string): string {
  return text.charAt(0).toUpperCase() + text.slice(1);
}

/**
 * The small badge that says the page is actually live.
 *
 * ⚠️ IT REPORTS THE TRANSPORT, NOT A DECORATION. A green "live" dot that means
 * nothing is worse than no dot: the one moment it matters is when the stream
 * has dropped and the diner is looking at a position that has stopped moving,
 * and that is precisely when a purely cosmetic badge would still be green.
 */
function LiveChip({
  connection,
  receivedAt,
  now,
}: {
  connection: string;
  receivedAt: number | null;
  now: number;
}) {
  if (connection === "connecting") {
    return (
      <span className="track-chip is-waiting">
        <span className="track-chip-dot" aria-hidden="true" />
        Connecting
      </span>
    );
  }

  if (connection === "offline") {
    return (
      <span className="track-chip is-offline">
        <span className="track-chip-dot" aria-hidden="true" />
        No signal
      </span>
    );
  }

  const checked =
    receivedAt !== null
      ? ago(new Date(receivedAt).toISOString(), now)
      : null;

  return (
    <span className={`track-chip ${connection === "live" ? "is-live" : "is-polling"}`}>
      <span className="track-chip-dot" aria-hidden="true" />
      {connection === "live" ? "Live" : "Updating"}
      {checked && connection !== "live" && (
        <span className="track-chip-age"> · {checked}</span>
      )}
    </span>
  );
}

/**
 * ⚠️ SUBMITTING AGAIN CORRECTS THE FIRST ANSWER — it is not a duplicate and not
 * an error. The Flow this page is opened from can be reopened for as long as the
 * message exists, so somebody changing their mind is ordinary rather than
 * exceptional, and the server updates the one row rather than refusing.
 */
function Feedback({
  token,
  order,
  onSaved,
}: {
  token: string;
  order: Tracking;
  onSaved: (next: Tracking) => void;
}) {
  const [rating, setRating] = useState(order.my_rating ?? 0);
  const [hovered, setHovered] = useState(0);
  const [comment, setComment] = useState(order.my_comment ?? "");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const already = order.my_rating !== null;
  const lit = hovered || rating;

  async function submit() {
    if (rating === 0) return;
    setBusy(true);
    setError(null);
    try {
      onSaved(
        await leaveFeedback(token, {
          rating,
          comment: comment.trim() || undefined,
        }),
      );
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Could not send that.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <section className="track-card track-feedback">
      <h2 className="track-subtitle">
        {already ? "Thanks for the feedback" : "How was it?"}
      </h2>

      <div className="track-stars" onMouseLeave={() => setHovered(0)}>
        {[1, 2, 3, 4, 5].map((value) => (
          <button
            key={value}
            type="button"
            onClick={() => setRating(value)}
            onMouseEnter={() => setHovered(value)}
            onFocus={() => setHovered(value)}
            onBlur={() => setHovered(0)}
            aria-label={`${value} out of 5`}
            aria-pressed={rating === value}
            className={`track-star${value <= lit ? " is-lit" : ""}`}
          >
            <svg viewBox="0 0 24 24" aria-hidden="true">
              <path d="M12 2.6l2.83 5.73 6.32.92-4.57 4.46 1.08 6.3L12 17.03l-5.66 2.98 1.08-6.3-4.57-4.46 6.32-.92z" />
            </svg>
          </button>
        ))}
      </div>

      <textarea
        value={comment}
        onChange={(event) => setComment(event.target.value)}
        rows={3}
        maxLength={1000}
        placeholder="Anything you'd like the kitchen to know? (optional)"
        className="track-textarea"
      />

      <button
        type="button"
        onClick={submit}
        disabled={rating === 0 || busy}
        className="track-submit"
      >
        {busy ? "Sending…" : already ? "Update" : "Send"}
      </button>

      {error && (
        <p role="alert" className="track-alert">
          {error}
        </p>
      )}
    </section>
  );
}

/**
 * ⚠️ NEUTRAL ON PURPOSE — NO SAFFRON, NO LOCKUP, NO NOKVO AURORA.
 * `app/h/layout.tsx` records the reasoning from the other direction: the diner's
 * order history is opened from the NOKVO Dine bot and should look like NOKVO,
 * and this page is the deliberate departure. A tracking link arrives in a
 * restaurant's own WhatsApp thread, mid-delivery, and belongs to that order;
 * wrapping it in another company's identity would read as having been handed
 * off to a third party at exactly the moment somebody is anxious about where
 * their dinner is. The restaurant's name is the first thing on the page, and
 * the design carries nobody else's.
 */
function Shell({ children }: { children: React.ReactNode }) {
  return <main className="track-page">{children}</main>;
}
