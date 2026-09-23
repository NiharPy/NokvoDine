"use client";

import { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";

import { getMapConfig, type MapSize, type Tracking } from "@/lib/api";
import { GoogleLiveMap } from "@/components/track/GoogleLiveMap";
import { LiveMap } from "@/components/track/LiveMap";

/**
 * Which map the diner gets.
 *
 * ⚠️ TWO IMPLEMENTATIONS, AND THE SECOND IS NOT DEAD CODE. The interactive
 * Google map needs a browser key, and a browser key is a credential that is
 * public by construction — so it is configuration a deployment opts into rather
 * than something this page can assume. Without it the page falls back to the
 * server-proxied static basemap, which needs no browser key at all because the
 * credential never leaves the server. That was the only map this page had until
 * now, and it is a complete answer to "where is my rider": it simply cannot be
 * panned.
 *
 * The fallback is also the failure path. A blocked script, a referrer
 * restriction that does not cover a preview domain, a phone with no route to
 * `maps.googleapis.com` — all of them land on a picture of the same streets
 * with the same markers, rather than on a blank rectangle.
 */
export function TrackMap({
  token,
  order,
  now,
  onResize,
}: {
  token: string;
  order: Tracking | null;
  now: number;
  onResize: (size: MapSize) => void;
}) {
  // `undefined` = not asked yet, `null` = asked and there is none.
  const [key, setKey] = useState<string | null | undefined>(undefined);
  const [refused, setRefused] = useState(false);

  useEffect(() => {
    let alive = true;
    getMapConfig()
      .then((config) => {
        if (alive) setKey(config.browser_key);
      })
      .catch(() => {
        // The static map is served by the same API this call just failed
        // against, so this is not a reason to give up on a map — it is a
        // reason to draw the one that does not need an answer first.
        if (alive) setKey(null);
      });
    return () => {
      alive = false;
    };
  }, []);

  const giveUp = useCallback(() => setRefused(true), []);

  // ⚠️ NEITHER MAP IS DRAWN UNTIL WE KNOW WHICH ONE, AND THAT IS A BILLING
  // DECISION AS MUCH AS A VISUAL ONE. Rendering the static map first and
  // swapping it for the interactive one looks better for about eighty
  // milliseconds and costs a *Static Maps request on every page load* — one
  // that is thrown away the instant the real map arrives, on the surface with
  // the highest view count in the product. The shell measures itself
  // immediately, so the order data is already in flight while this resolves;
  // only the picture waits.
  if (key === undefined) {
    return <MapShell onResize={onResize} />;
  }

  if (key === null || refused) {
    return <LiveMap token={token} order={order} now={now} onResize={onResize} />;
  }

  return (
    <GoogleLiveMap
      apiKey={key}
      order={order}
      now={now}
      onResize={onResize}
      onUnavailable={giveUp}
    />
  );
}


/**
 * The map-shaped hole, while we find out which map goes in it.
 *
 * It measures, because `useTracking` cannot ask for anything until it knows how
 * much room there is — the frame the server suggests depends on it. Waiting for
 * the map choice before measuring would delay the order data too, and the order
 * data is the part the diner is actually waiting for.
 */
function MapShell({ onResize }: { onResize: (size: MapSize) => void }) {
  const box = useRef<HTMLDivElement>(null);

  useLayoutEffect(() => {
    const element = box.current;
    if (!element) return;
    const report = () =>
      onResize({ width: element.clientWidth, height: element.clientHeight });
    report();
    const observer = new ResizeObserver(report);
    observer.observe(element);
    return () => observer.disconnect();
  }, [onResize]);

  return (
    <div ref={box} className="track-map" aria-hidden="true">
      <div className="track-map-empty">
        <div className="track-map-shimmer" />
      </div>
    </div>
  );
}
