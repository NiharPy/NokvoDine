"use client";

import { useEffect, useLayoutEffect, useRef, useState } from "react";

import { trackingMapUrl, type MapFrame, type MapSize, type Tracking } from "@/lib/api";
import { bearing, contains, place } from "@/lib/track/mercator";
import {
  DOOR_GLYPH,
  DOOR_RING,
  KITCHEN_RING,
  RIDER_CORE,
  RIDER_DISC,
  RIDER_HEADING,
  RIDER_PULSE,
} from "@/components/track/markers";

/**
 * Where the rider is, drawn on top of a map instead of inside one.
 *
 * ⚠️ THE ONE IDEA THIS COMPONENT IS BUILT ON. The old page fetched a PNG with
 * the rider's pin baked into it, every fifteen seconds. The pin therefore could
 * not move without a network round trip, the whole picture blinked white while
 * that trip happened, and the rider arrived a hundred metres from where they
 * had been, instantly, with no indication of direction. Here the PNG is streets
 * only and changes every few hundred metres; everything that moves is drawn in
 * SVG over it and is animated between positions. The map stops being a
 * screenshot that refreshes and starts being a map.
 *
 * ⚠️ THE FRAME IS STICKY, AND THAT IS WHAT KEEPS IT STILL. The server offers a
 * frame with every update. Taking each one would refetch the basemap whenever
 * the rider crossed a grid line — the flicker again, by a different route. This
 * keeps the frame it has until something it must draw is close to falling off
 * the edge, and only then accepts the new one.
 *
 * ⚠️ AND IT DRAWS NOTHING IT WAS NOT GIVEN. `rider_lat`/`rider_lng` are null
 * before a trip starts and null the moment it ends — the server's rule, argued
 * in `backend/app/self_delivery/tracking.py`. There is no last-known position
 * cached in here to fall back on, deliberately: the absence is the correct
 * picture, not a gap to paper over.
 */

/** How long the marker takes to travel to a newly reported position. Long
 *  enough to read as movement, short enough that the dot is not lying about
 *  where the rider is by the time it settles. */
const GLIDE_MS = 1_200;

/** A fix older than this stops being presented as live. The rider is probably
 *  in a lift, a basement, or a dead patch of the ring road; the marker fades
 *  and the page says when it was last seen rather than implying it is now. */
export const STALE_AFTER_MS = 90_000;

/** Metres per pixel at the equator, at zoom 0. Scaled by latitude and zoom to
 *  size the accuracy halo in real distance rather than a made-up radius. */
const EQUATOR_MPP = 156_543.03392;

function metresPerPixel(lat: number, zoom: number): number {
  return (EQUATOR_MPP * Math.cos((lat * Math.PI) / 180)) / 2 ** zoom;
}

function useColorScheme(): "light" | "dark" {
  const [scheme, setScheme] = useState<"light" | "dark">("light");
  useEffect(() => {
    const query = window.matchMedia("(prefers-color-scheme: dark)");
    const read = () => setScheme(query.matches ? "dark" : "light");
    read();
    query.addEventListener("change", read);
    return () => query.removeEventListener("change", read);
  }, []);
  return scheme;
}

/**
 * Whether to keep the frame already on screen or take the one just offered.
 *
 * A frame is kept while it still holds everything that has to be drawn, with an
 * inset to spare — so a marker never sits half off the edge waiting for the next
 * reframe, and the basemap is not refetched for every grid line the rider
 * crosses. A frame of a different SIZE is never kept: it is the wrong shape for
 * the element, whatever it happens to contain.
 */
function keepOrAdopt(
  held: MapFrame | null,
  offered: MapFrame | null,
  order: Tracking | null,
): MapFrame | null {
  if (!offered) return held;
  if (!held) return offered;
  if (held.width !== offered.width || held.height !== offered.height) {
    return offered;
  }

  const mustHold: Array<[number, number]> = [];
  if (order?.rider_lat != null && order.rider_lng != null) {
    mustHold.push([order.rider_lat, order.rider_lng]);
  }
  if (order?.dest_lat != null && order.dest_lng != null) {
    mustHold.push([order.dest_lat, order.dest_lng]);
  }

  return mustHold.every(([lat, lng]) => contains(held, lat, lng)) ? held : offered;
}

export function LiveMap({
  token,
  order,
  now,
  onResize,
}: {
  token: string;
  order: Tracking | null;
  /** The ticking clock from `useNow`, so staleness re-renders without this
   *  component owning a second timer. */
  now: number;
  onResize: (size: MapSize) => void;
}) {
  const scheme = useColorScheme();
  const box = useRef<HTMLDivElement>(null);
  const rider = useRef<SVGGElement>(null);

  const [frame, setFrame] = useState<MapFrame | null>(null);
  const [basemapFailed, setBasemapFailed] = useState(false);

  // ------------------------------------------------------------- measuring
  //
  // The frame the server picks depends on how much room this element has, so
  // the size has to go up before the first answer can come down.
  useLayoutEffect(() => {
    const element = box.current;
    if (!element) return;

    const report = () =>
      onResize({
        width: element.clientWidth,
        height: element.clientHeight,
      });

    report();
    const observer = new ResizeObserver(report);
    observer.observe(element);
    return () => observer.disconnect();
  }, [onResize]);

  // ------------------------------------------------------------- the frame
  //
  // ⚠️ CHOSEN DURING RENDER, NOT IN AN EFFECT. Adjusting state while rendering
  // is the pattern React documents for exactly this shape — state derived from
  // a prop that has to REMEMBER what it last chose. Done in an effect it would
  // paint once with the old frame and again with the new one, which on a
  // reframe means the markers visibly land in the wrong street and then correct
  // themselves.
  const offered = order?.map ?? null;
  const chosen = keepOrAdopt(frame, offered, order);
  if (chosen !== frame) setFrame(chosen);

  // ------------------------------------------------------------ the gliding
  //
  // ⚠️ ANIMATED BY MUTATING THE NODE, NOT BY SETTING STATE. Sixty renders a
  // second of a React tree that contains a form and a timeline is how a phone's
  // battery disappears; the only thing that changes between frames is one
  // `transform`, so that is the only thing written.
  const target = useRef<{ x: number; y: number } | null>(null);
  const shown = useRef<{ x: number; y: number } | null>(null);

  const riderLat = order?.rider_lat ?? null;
  const riderLng = order?.rider_lng ?? null;

  useEffect(() => {
    if (!frame || riderLat == null || riderLng == null) {
      target.current = null;
      shown.current = null;
      return;
    }

    const next = place(frame, riderLat, riderLng);
    target.current = next;

    // First sighting, or a reframe: appear where you are rather than gliding in
    // from wherever the previous frame happened to put you.
    if (!shown.current) {
      shown.current = next;
      rider.current?.setAttribute("transform", `translate(${next.x} ${next.y})`);
      return;
    }

    const from = { ...shown.current };
    const started = performance.now();
    let raf = 0;

    const step = (at: number) => {
      const t = Math.min(1, (at - started) / GLIDE_MS);
      // Ease out: a rider decelerating into a position reads as arriving there,
      // where a linear tween reads as a slide that stops dead.
      const eased = 1 - (1 - t) ** 3;
      const x = from.x + (next.x - from.x) * eased;
      const y = from.y + (next.y - from.y) * eased;
      shown.current = { x, y };
      rider.current?.setAttribute("transform", `translate(${x} ${y})`);
      if (t < 1) raf = requestAnimationFrame(step);
    };

    raf = requestAnimationFrame(step);
    return () => cancelAnimationFrame(raf);
  }, [frame, riderLat, riderLng]);

  // ------------------------------------------------------------ the drawing
  if (!frame) {
    return (
      <div ref={box} className="track-map track-map-empty" aria-hidden="true">
        <div className="track-map-shimmer" />
      </div>
    );
  }

  const trail = (order?.rider_trail ?? []).map((point) => ({
    ...point,
    ...place(frame, point.lat, point.lng),
  }));

  const door =
    order?.dest_lat != null && order?.dest_lng != null
      ? place(frame, order.dest_lat, order.dest_lng)
      : null;
  const kitchen =
    order?.origin_lat != null && order?.origin_lng != null
      ? place(frame, order.origin_lat, order.origin_lng)
      : null;

  const riderAt =
    riderLat != null && riderLng != null ? place(frame, riderLat, riderLng) : null;

  const reportedAt = order?.rider_reported_at
    ? Date.parse(order.rider_reported_at)
    : null;
  const stale = reportedAt !== null && now - reportedAt > STALE_AFTER_MS;

  // Which way they are pointing. Measured over the last leg of the trail, and
  // omitted rather than guessed when there is only one fix.
  const heading =
    trail.length >= 2 ? bearing(trail[trail.length - 2], trail[trail.length - 1]) : null;

  // ⚠️ DRAWN ONLY WHEN IT MEANS SOMETHING, WITH NO MINIMUM SIZE. A halo forced
  // to at least the width of the marker is a halo on every fix, including the
  // five-metre ones — which teaches the diner to ignore it, so the one that
  // matters (a handset indoors claiming three hundred metres) reads as
  // decoration. Below the marker's own radius the uncertainty is smaller than
  // the dot already is, and the honest drawing of that is no circle at all.
  const spread =
    order?.rider_accuracy_m != null
      ? order.rider_accuracy_m / metresPerPixel(frame.center_lat, frame.zoom)
      : null;
  const halo = spread !== null && spread > 18 ? Math.min(150, spread) : null;

  return (
    <div ref={box} className="track-map">
      {!basemapFailed && (
        /* A server-proxied PNG at a URL derived from the frame, not a
           known-dimension asset next/image can optimise. The whole caching
           design is that this URL is stable and the browser answers it from
           cache; routing it through the optimiser adds a second cache that does
           not know that, on an image whose bytes we already control. */
        // eslint-disable-next-line @next/next/no-img-element
        <img
          key={`${frame.key}:${scheme}`}
          src={trackingMapUrl(token, frame, scheme)}
          alt=""
          aria-hidden="true"
          onError={() => setBasemapFailed(true)}
          className="track-map-base"
        />
      )}

      <svg
        className="track-map-ink"
        viewBox={`0 0 ${frame.width} ${frame.height}`}
        preserveAspectRatio="xMidYMid slice"
        role="img"
        aria-label={
          riderAt
            ? `A map showing ${order?.rider_name ?? "your rider"} on the way to your address`
            : "A map showing where your order is going"
        }
      >
        <defs>
          <linearGradient id="track-trail" x1="0" y1="0" x2="1" y2="0">
            <stop offset="0%" stopColor="var(--track-route)" stopOpacity="0" />
            <stop offset="100%" stopColor="var(--track-route)" stopOpacity="0.9" />
          </linearGradient>
          <filter id="track-lift" x="-60%" y="-60%" width="220%" height="220%">
            <feDropShadow
              dx="0"
              dy="2"
              stdDeviation="3"
              floodColor="#000"
              floodOpacity="0.28"
            />
          </filter>
        </defs>

        {/* The straight line between rider and door. Not a route — we do not
            ask anybody for one — so it is drawn faint and dashed, which is what
            "as the crow flies" looks like when a picture has to say it. */}
        {riderAt && door && (
          <line
            className="track-asthecrow"
            x1={riderAt.x}
            y1={riderAt.y}
            x2={door.x}
            y2={door.y}
          />
        )}

        {/* Where they have just been. The gradient fades the oldest end out, so
            the line reads as a direction rather than a boundary. */}
        {trail.length >= 2 && (
          <polyline
            className="track-trail"
            points={trail.map((p) => `${p.x},${p.y}`).join(" ")}
          />
        )}

        {/* ⚠️ A RINGED DOT AND NOT A GLYPH, WHICH IS A LEGIBILITY DECISION
            RATHER THAN A LAZY ONE. This marker is eighteen pixels across on a
            phone; a chef's hat or a storefront drawn inside it resolves to
            three grey specks and reads as damage on the map. The door keeps its
            house because the door is the one the diner is looking for, and one
            glyph against one plain marker is a hierarchy — two competing glyphs
            at this size are just noise. */}
        {kitchen && (
          <g transform={`translate(${kitchen.x} ${kitchen.y})`} className="track-pin track-pin-kitchen">
            <title>The kitchen</title>
            <circle className="track-pin-disc" r={KITCHEN_RING} filter="url(#track-lift)" />
          </g>
        )}

        {door && (
          <g transform={`translate(${door.x} ${door.y})`} className="track-pin track-pin-door">
            <title>Your address</title>
            <circle className="track-pin-disc" r={DOOR_RING} filter="url(#track-lift)" />
            <path className="track-pin-glyph" d={DOOR_GLYPH} />
          </g>
        )}

        {riderAt && (
          <g ref={rider} className={`track-rider${stale ? " is-stale" : ""}`}>
            {halo !== null && <circle className="track-rider-accuracy" r={halo} />}
            {!stale && <circle className="track-rider-pulse" r={RIDER_PULSE} />}
            {/* ⚠️ A PLAIN DISC, AND THE BICYCLE THAT WAS HERE IS GONE ON
                PURPOSE. Twenty pixels of marker cannot hold two wheels, a frame
                and a rider: at real size it resolved to a smudge that read as a
                rendering fault rather than as a person. The identity is carried
                where there is room for it — the card at the foot of the map
                says who is on the way — and what the marker has to do is be
                unmistakably THE live thing on the picture. A disc with a ring
                around it, pulsing, does that at any size. */}
            {heading !== null && !stale && (
              <path
                className="track-rider-heading"
                transform={`rotate(${heading})`}
                d={RIDER_HEADING}
              />
            )}
            <circle className="track-rider-dot" r={RIDER_DISC} filter="url(#track-lift)" />
            <circle className="track-rider-core" r={RIDER_CORE} />
          </g>
        )}
      </svg>

      {basemapFailed && (
        <p className="track-map-note">
          The map didn&rsquo;t load, but the positions above it are current.
        </p>
      )}
    </div>
  );
}
