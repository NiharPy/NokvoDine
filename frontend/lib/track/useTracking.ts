"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import {
  ApiError,
  getTracking,
  trackingStreamUrl,
  type MapSize,
  type Tracking,
} from "@/lib/api";

/**
 * The diner's order, kept live.
 *
 * ⚠️ WHY THERE ARE TWO TRANSPORTS AND NOT ONE. The stream is the live answer:
 * the server pushes the moment a ping lands, so "where is my rider" is at most
 * a couple of seconds old instead of the fifteen the old poll guaranteed. But a
 * page that has only a stream shows an empty screen wherever
 * `text/event-stream` does not survive the network — some Indian mobile proxies
 * buffer it into uselessness, and a corporate wifi will strip it outright — and
 * a tracking link is opened on exactly those networks. So: one ordinary fetch
 * paints the page immediately, the stream takes over if it connects, and a poll
 * takes over if the stream cannot. The diner is never shown the plumbing.
 */

export type Connection =
  /** No answer yet — the first fetch is in flight. */
  | "connecting"
  /** The stream is open. Updates arrive when they happen. */
  | "live"
  /** The stream would not hold; falling back to asking every few seconds. */
  | "polling"
  /** Neither worked. What is on screen is the last thing we knew. */
  | "offline"
  /** Delivered or cancelled. Nothing further can change, so nothing is asked. */
  | "settled"
  /** The token stopped resolving. */
  | "gone";

/** How often the fallback asks. Slower than the stream's push by design — this
 *  is the path that runs on the worst network in the set. */
const POLL_MS = 10_000;

/** Consecutive stream failures tolerated before the fallback takes over. One
 *  dropped connection on a moving bike is ordinary; three in a row is a
 *  network that will not carry this. */
const STREAM_STRIKES = 3;

/** The map size is rounded to this before it reaches a URL. Without it, every
 *  pixel of a resizing window is a different frame request. */
const SIZE_STEP = 40;

function quantise(size: MapSize | null): MapSize | null {
  if (!size) return null;
  return {
    width: Math.max(SIZE_STEP, Math.round(size.width / SIZE_STEP) * SIZE_STEP),
    height: Math.max(SIZE_STEP, Math.round(size.height / SIZE_STEP) * SIZE_STEP),
  };
}

export function useTracking(token: string, size: MapSize | null) {
  const [order, setOrder] = useState<Tracking | null>(null);
  const [connection, setConnection] = useState<Connection>("connecting");
  const [error, setError] = useState<string | null>(null);
  /** Local clock at the last successful update, for "checked N seconds ago". */
  const [receivedAt, setReceivedAt] = useState<number | null>(null);

  const boxed = useMemo(() => quantise(size), [size]);
  const sizeKey = boxed ? `${boxed.width}x${boxed.height}` : "";

  const accept = useCallback((next: Tracking) => {
    setOrder(next);
    setReceivedAt(Date.now());
    setError(null);
  }, []);

  const refresh = useCallback(async () => {
    try {
      accept(await getTracking(token, boxed ?? undefined));
      return true;
    } catch (err) {
      if (err instanceof ApiError && err.status === 404) {
        setConnection("gone");
        return true;
      }
      setError(
        err instanceof ApiError ? err.message : "Could not reach the kitchen.",
      );
      return false;
    }
    // `boxed` is a fresh object each render; `sizeKey` is what actually changes.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [token, sizeKey, accept]);

  // ------------------------------------------------------------ first paint
  //
  // Before the map has measured itself there is no size to ask with, so this
  // waits for one. It is one frame, not a spinner the diner sees.
  useEffect(() => {
    if (!boxed) return;
    void refresh();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [token, sizeKey]);

  // ------------------------------------------------------------- the stream
  const strikes = useRef(0);
  const [degraded, setDegraded] = useState(false);

  // Decided once, in a lazy initialiser, rather than discovered inside an
  // effect. It is read only by effects — never rendered — so the server pass
  // seeing `false` and the client seeing `true` cannot produce a hydration
  // mismatch.
  const [streamable] = useState(
    () => typeof window !== "undefined" && "EventSource" in window,
  );
  const streaming = streamable && !degraded;

  useEffect(() => {
    if (!boxed || !streaming) return;

    const stream = new EventSource(trackingStreamUrl(token, boxed));

    stream.addEventListener("tracking", (event) => {
      strikes.current = 0;
      setConnection("live");
      try {
        accept(JSON.parse((event as MessageEvent).data) as Tracking);
      } catch {
        // A malformed frame is not worth showing anybody. The next one, or the
        // fallback, carries the same information.
      }
    });

    stream.addEventListener("settled", () => {
      setConnection("settled");
      stream.close();
    });

    stream.addEventListener("gone", () => {
      setConnection("gone");
      stream.close();
    });

    stream.onopen = () => {
      strikes.current = 0;
      setConnection("live");
    };

    stream.onerror = () => {
      // ⚠️ TWO DIFFERENT FAILURES ARRIVE HERE. `CONNECTING` means the browser
      // dropped the socket and is already retrying — ordinary on a moving
      // phone, and nothing to do. `CLOSED` means the response was not a stream
      // at all (a 404, a proxy's error page) and `EventSource` will never try
      // again, so waiting for it is waiting forever.
      if (stream.readyState === EventSource.CLOSED) {
        setDegraded(true);
        return;
      }
      strikes.current += 1;
      if (strikes.current >= STREAM_STRIKES) {
        stream.close();
        setDegraded(true);
      }
    };

    return () => stream.close();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [token, sizeKey, streaming, accept]);

  // ----------------------------------------------------------- the fallback
  //
  // ⚠️ "SETTLED" IS DERIVED FROM THE ORDER, NOT STORED ALONGSIDE IT. A delivered
  // order is delivered whichever transport said so, and a second copy of that
  // fact in state is a second thing that can be one update behind — which here
  // would mean a page still politely asking about an order that finished.
  const settled =
    connection === "gone" ||
    order?.status === "completed" ||
    order?.status === "cancelled";

  useEffect(() => {
    if (streaming || settled || !boxed) return;

    let alive = true;
    const ask = async () => {
      const ok = await refresh();
      if (!alive) return;
      setConnection(ok ? "polling" : "offline");
    };

    void ask();
    const timer = setInterval(ask, POLL_MS);
    return () => {
      alive = false;
      clearInterval(timer);
    };
  }, [streaming, settled, refresh, boxed]);

  return {
    order,
    // A settled order is a receipt: say so whatever the transport last reported,
    // rather than leaving a "Live" badge on a page where nothing can change.
    connection: settled && connection !== "gone" ? "settled" : connection,
    error,
    receivedAt,
    refresh,
    setOrder,
  };
}

/**
 * A clock that ticks, for text that ages — "updated 8 seconds ago".
 *
 * ⚠️ IT EXISTS BECAUSE THE ALTERNATIVE IS A LIE THAT GETS WORSE. Rendering
 * "just now" once and never re-rendering it means a page left open for ten
 * minutes still claims the rider was seen a moment ago. One interval, shared by
 * every caller on the page, is what keeps that honest.
 */
export function useNow(everyMs = 1000): number {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const timer = setInterval(() => setNow(Date.now()), everyMs);
    return () => clearInterval(timer);
  }, [everyMs]);
  return now;
}

/** "just now", "12s ago", "4 min ago". Null in, null out. */
export function ago(iso: string | null, now: number): string | null {
  if (!iso) return null;
  const seconds = Math.max(0, Math.round((now - Date.parse(iso)) / 1000));
  if (!Number.isFinite(seconds)) return null;
  if (seconds < 5) return "just now";
  if (seconds < 60) return `${seconds}s ago`;
  const minutes = Math.round(seconds / 60);
  if (minutes < 60) return `${minutes} min ago`;
  const hours = Math.round(minutes / 60);
  return `${hours} hr ago`;
}
