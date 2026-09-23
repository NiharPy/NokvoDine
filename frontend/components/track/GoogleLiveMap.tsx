"use client";

import { useCallback, useEffect, useRef, useState } from "react";

import type { MapSize, Tracking } from "@/lib/api";
import { loadGoogleMaps, onKeyRejected } from "@/lib/track/googleMaps";
import { DAY, NIGHT } from "@/lib/track/mapStyle";
import { bearing } from "@/lib/track/mercator";
import {
  DOOR_SVG,
  KITCHEN_SVG,
  RIDER_SVG,
} from "@/components/track/markers";

/**
 * The real Google map, with the rider moving on it.
 *
 * ⚠️ WHY THE MARKERS ARE A CUSTOM OVERLAY RATHER THAN `google.maps.Marker`.
 * The classic `Marker` is deprecated, and its replacement,
 * `AdvancedMarkerElement`, requires a cloud-configured **Map ID** — a second
 * thing to create, name and carry in an environment variable before anybody
 * sees a map at all, and one that would also override the inline styling in
 * `lib/track/mapStyle.ts`. A DOM overlay needs nothing but the API key, and it
 * lets the rider keep the pulsing marker the static fallback draws, in the same
 * CSS, animated by the same rules.
 *
 * ⚠️ AND WHY THE RIDER IS ANIMATED IN DEGREES, NOT IN PIXELS. The diner can pan
 * and zoom this map while the rider is mid-glide. Tweening a pixel position
 * would send the marker to where the rider used to be on a map that has since
 * moved; tweening the coordinate and re-projecting every frame is correct under
 * any camera.
 *
 * ⚠️ THE PRIVACY RULE IS UNCHANGED AND STILL LIVES ON THE SERVER. Nothing here
 * decides whether a rider may be shown: `rider_lat`/`rider_lng` are null before
 * a trip starts and null the moment it ends (`tracking.fix_of`), and this draws
 * only what it is given. There is no last-known position cached in here.
 */

/** How long the marker takes to travel to a newly reported position. */
const GLIDE_MS = 1_200;

/** A fix older than this stops being presented as live. */
export const STALE_AFTER_MS = 90_000;

/** Room left around the fitted bounds. The foot is deeper because the rider
 *  card floats there and would otherwise sit on top of the door. */
const FIT_PADDING = { top: 56, right: 44, bottom: 104, left: 44 };

type LatLngLiteral = google.maps.LatLngLiteral;

export function GoogleLiveMap({
  apiKey,
  order,
  now,
  onResize,
  onUnavailable,
}: {
  apiKey: string;
  order: Tracking | null;
  now: number;
  onResize: (size: MapSize) => void;
  /** Called when the API will not load at all, so the page can drop back to
   *  the server-proxied static basemap rather than showing a blank rectangle. */
  onUnavailable: () => void;
}) {
  const host = useRef<HTMLDivElement>(null);
  const map = useRef<google.maps.Map | null>(null);
  const api = useRef<typeof google.maps | null>(null);

  const layer = useRef<google.maps.OverlayView | null>(null);
  const nodes = useRef<{
    door?: HTMLElement;
    kitchen?: HTMLElement;
    rider?: HTMLElement;
  }>({});
  const shapes = useRef<{
    trail?: google.maps.Polyline;
    crow?: google.maps.Polyline;
    accuracy?: google.maps.Circle;
  }>({});

  const [ready, setReady] = useState(false);
  const [steered, setSteered] = useState(false);

  // The rider's animated position, in degrees. Read by `paint` on every frame
  // and every map movement; never rendered through React.
  const shown = useRef<LatLngLiteral | null>(null);
  const glide = useRef(0);

  // The current order, for callbacks that outlive a render. Google's listeners
  // and the overlay's `draw()` are attached once and must not close over a
  // stale prop.
  //
  // ⚠️ WRITTEN IN AN EFFECT, NOT DURING RENDER. A render can be thrown away or
  // replayed under concurrent React, and a ref mutated during one keeps the
  // value from a render that never committed. The cost is that `draw()` firing
  // between a commit and this effect paints one frame from the previous order —
  // a marker a few metres behind itself, for sixteen milliseconds.
  const latest = useRef<Tracking | null>(order);
  useEffect(() => {
    latest.current = order;
  }, [order]);

  // `fitBounds` moves the camera, which fires the same events a diner's pinch
  // does. This says which of the two just happened.
  const ours = useRef(false);

  // -------------------------------------------------------------- measuring
  useEffect(() => {
    const element = host.current;
    if (!element) return;
    const report = () =>
      onResize({ width: element.clientWidth, height: element.clientHeight });
    report();
    const observer = new ResizeObserver(report);
    observer.observe(element);
    return () => observer.disconnect();
  }, [onResize]);

  // ------------------------------------------------------------- the paint
  //
  // Everything that has to line up with the streets is positioned here, from
  // the projection as it is at this instant. Called by Google on every pan and
  // zoom frame, and by the glide loop in between.
  const paint = useCallback(() => {
    const projection = layer.current?.getProjection();
    const maps = api.current;
    if (!projection || !maps) return;

    const at = (point: LatLngLiteral | null, element?: HTMLElement) => {
      if (!element) return;
      if (!point) {
        element.style.display = "none";
        return;
      }
      const pixel = projection.fromLatLngToDivPixel(
        new maps.LatLng(point.lat, point.lng),
      );
      if (!pixel) return;
      element.style.display = "";
      // `translate(-50%, -50%)` after the move, so the marker's own centre —
      // not its top-left corner — lands on the coordinate.
      element.style.transform =
        `translate(${pixel.x}px, ${pixel.y}px) translate(-50%, -50%)`;
    };

    const current = latest.current;
    at(
      current?.dest_lat != null && current.dest_lng != null
        ? { lat: current.dest_lat, lng: current.dest_lng }
        : null,
      nodes.current.door,
    );
    at(
      current?.origin_lat != null && current.origin_lng != null
        ? { lat: current.origin_lat, lng: current.origin_lng }
        : null,
      nodes.current.kitchen,
    );
    at(shown.current, nodes.current.rider);
  }, []);

  // ⚠️ THE FAILURE THAT LOOKS LIKE SUCCESS. A rejected key still loads the
  // script and still builds a map — it just paints grey tiles stamped "For
  // development purposes only" under a dialog. `onKeyRejected` is Google's own
  // hook for that case, and it is what drops the page onto the static basemap
  // instead of leaving a diner staring at a watermark.
  useEffect(() => onKeyRejected(onUnavailable), [onUnavailable]);

  // --------------------------------------------------------------- the map
  useEffect(() => {
    let cancelled = false;

    loadGoogleMaps(apiKey)
      .then((maps) => {
        if (cancelled || !host.current) return;
        api.current = maps;

        const dark = window.matchMedia("(prefers-color-scheme: dark)").matches;
        const created = new maps.Map(host.current, {
          center: { lat: 17.385, lng: 78.4867 },
          zoom: 13,
          styles: dark ? NIGHT : DAY,
          // ⚠️ `cooperative`, NOT `greedy`. This map is a panel inside a page
          // with the order details below it; greedy means a thumb dragged to
          // scroll the page pans the map instead and the diner cannot reach
          // their own total. Two fingers pan here, and the fullscreen control
          // below is the way out for anybody who wants to explore.
          gestureHandling: "cooperative",
          // ⚠️ EVERY DEFAULT CONTROL OFF, AND REPLACED BELOW. Google's are
          // opaque white chips with a hard shadow; on this page's warm-charcoal
          // map in dark mode they are three bright slabs covering the streets
          // the diner is trying to read. The camera control it now adds by
          // default — tilt and rotate — is a third of that clutter spent on
          // gestures nobody tracking a dinner needs.
          disableDefaultUI: true,
          clickableIcons: false,
          // ⚠️ NOT COVERED BY `disableDefaultUI`, AND NOT ATTRIBUTION EITHER.
          // Google leaves a "Keyboard shortcuts" chip in the footer beside the
          // logo. The logo and the "Map data © / Terms" links are a condition
          // of the Maps Platform terms and stay; this one is a control, it is
          // for a keyboard nobody tracking a delivery is holding, and it
          // crowds the strip the terms actually require.
          keyboardShortcuts: false,
        });
        map.current = created;

        // The overlay that carries the markers.
        const Layer = class extends maps.OverlayView {
          private box = document.createElement("div");
          onAdd() {
            this.box.style.position = "absolute";
            this.box.style.inset = "0 auto auto 0";
            for (const [name, html] of [
              ["kitchen", KITCHEN_SVG],
              ["door", DOOR_SVG],
              ["rider", RIDER_SVG],
            ] as const) {
              const holder = document.createElement("div");
              holder.className = "track-marker-holder";
              holder.innerHTML = html;
              this.box.appendChild(holder);
              nodes.current[name] = holder;
            }
            // `overlayLayer` rather than `overlayMouseTarget`: these markers
            // are not clickable, and a transparent 48px box over the map that
            // swallows drags is how a map stops panning where the rider is.
            this.getPanes()?.overlayLayer.appendChild(this.box);
          }
          draw() {
            paint();
          }
          onRemove() {
            this.box.remove();
          }
        };

        const overlay = new Layer();
        overlay.setMap(created);
        layer.current = overlay;

        shapes.current.trail = new maps.Polyline({
          map: created,
          path: [],
          strokeColor: dark ? "#8fb4e8" : "#4a6fa5",
          strokeOpacity: 0.65,
          strokeWeight: 5,
          clickable: false,
          zIndex: 2,
        });

        // ⚠️ DOTTED, BECAUSE IT IS NOT A ROUTE. Nothing here asks Google for
        // directions — `rider_km_away` is straight-line and the API says so
        // rather than dressing it up as an ETA. A solid line between the rider
        // and the door would claim a road that may not exist.
        shapes.current.crow = new maps.Polyline({
          map: created,
          path: [],
          strokeOpacity: 0,
          clickable: false,
          zIndex: 1,
          icons: [
            {
              icon: {
                path: maps.SymbolPath.CIRCLE,
                fillColor: dark ? "#8fb4e8" : "#4a6fa5",
                fillOpacity: 0.55,
                strokeOpacity: 0,
                scale: 2,
              },
              offset: "0",
              repeat: "11px",
            },
          ],
        });

        shapes.current.accuracy = new maps.Circle({
          map: created,
          // Hidden until there is a fix vague enough to be worth drawing —
          // a circle with no centre yet must not flash at (0, 0).
          visible: false,
          center: { lat: 0, lng: 0 },
          radius: 0,
          strokeColor: "#12a170",
          strokeOpacity: 0.28,
          strokeWeight: 1,
          fillColor: "#12a170",
          fillOpacity: 0.1,
          clickable: false,
          zIndex: 0,
        });

        // Which camera moves were the diner's. `fitBounds` fires the same
        // events, so it is flagged rather than guessed at.
        created.addListener("dragstart", () => setSteered(true));
        created.addListener("zoom_changed", () => {
          if (!ours.current) setSteered(true);
        });
        created.addListener("idle", () => {
          ours.current = false;
        });

        setReady(true);
      })
      .catch(() => {
        if (!cancelled) onUnavailable();
      });

    return () => {
      cancelled = true;
      layer.current?.setMap(null);
      shapes.current.trail?.setMap(null);
      shapes.current.crow?.setMap(null);
      shapes.current.accuracy?.setMap(null);
      layer.current = null;
      map.current = null;
      nodes.current = {};
      shapes.current = {};
    };
  }, [apiKey, paint, onUnavailable]);

  // ---------------------------------------------------------------- theme
  useEffect(() => {
    if (!ready) return;
    const query = window.matchMedia("(prefers-color-scheme: dark)");
    const repaint = () =>
      map.current?.setOptions({ styles: query.matches ? NIGHT : DAY });
    query.addEventListener("change", repaint);
    return () => query.removeEventListener("change", repaint);
  }, [ready]);

  // ------------------------------------------------------------- the frame
  const fit = useCallback(() => {
    const maps = api.current;
    const created = map.current;
    const current = latest.current;
    if (!maps || !created) return;

    const bounds = new maps.LatLngBounds();
    let held = 0;
    const hold = (lat: number | null, lng: number | null) => {
      if (lat == null || lng == null) return;
      bounds.extend(new maps.LatLng(lat, lng));
      held += 1;
    };

    // While a rider is moving, the journey that matters is rider-to-door and
    // the kitchen is behind them. Before that, the two ends ARE the story.
    hold(current?.rider_lat ?? null, current?.rider_lng ?? null);
    hold(current?.dest_lat ?? null, current?.dest_lng ?? null);
    if (current?.rider_lat == null) {
      hold(current?.origin_lat ?? null, current?.origin_lng ?? null);
    }
    if (held === 0) return;

    ours.current = true;
    if (held === 1) {
      // One point says nothing about how far to zoom out, so this is a choice
      // rather than a calculation: close enough to read street names.
      created.setCenter(bounds.getCenter());
      created.setZoom(15);
      return;
    }
    created.fitBounds(bounds, FIT_PADDING);
  }, []);

  const recentre = useCallback(() => {
    setSteered(false);
    fit();
  }, [fit]);

  const nudgeZoom = useCallback((by: number) => {
    const created = map.current;
    if (!created) return;
    // Flagged as ours so the zoom listener does not read a button press as the
    // diner taking the camera — they pressed a control this page drew, and the
    // auto-framing should still follow the rider.
    ours.current = true;
    created.setZoom((created.getZoom() ?? 14) + by);
  }, []);

  // ⚠️ FEATURE-DETECTED, BECAUSE iOS SAFARI ON A PHONE HAS NO ELEMENT
  // FULLSCREEN. Offering a button that silently does nothing is worse than not
  // offering one — and iPhones are most of what opens a tracking link.
  const [canExpand, setCanExpand] = useState(false);
  const [expanded, setExpanded] = useState(false);

  useEffect(() => {
    setCanExpand(typeof document !== "undefined" && document.fullscreenEnabled);
    const watch = () => setExpanded(!!document.fullscreenElement);
    document.addEventListener("fullscreenchange", watch);
    return () => document.removeEventListener("fullscreenchange", watch);
  }, []);

  const toggleExpand = useCallback(() => {
    const shell = host.current?.parentElement;
    if (!shell) return;
    if (document.fullscreenElement) void document.exitFullscreen();
    else void shell.requestFullscreen().catch(() => setCanExpand(false));
  }, []);

  // First real fix, or a point drifting off the edge — but never once the
  // diner has taken the camera. A map that snaps back while somebody is
  // looking at their own street is a map fighting its reader.
  const framed = useRef(false);
  const riderLat = order?.rider_lat ?? null;
  const riderLng = order?.rider_lng ?? null;
  const destLat = order?.dest_lat ?? null;

  useEffect(() => {
    if (!ready || steered) return;
    const created = map.current;
    const maps = api.current;
    if (!created || !maps) return;

    if (!framed.current) {
      framed.current = true;
      fit();
      return;
    }

    const bounds = created.getBounds();
    if (!bounds) return;
    const outside = ([lat, lng]: [number | null, number | null]) =>
      lat != null && lng != null && !bounds.contains(new maps.LatLng(lat, lng));

    if (
      outside([riderLat, riderLng]) ||
      outside([order?.dest_lat ?? null, order?.dest_lng ?? null])
    ) {
      fit();
    }
  }, [ready, steered, riderLat, riderLng, destLat, fit, order]);

  // ------------------------------------------------------------ the gliding
  useEffect(() => {
    if (!ready) return;

    if (riderLat == null || riderLng == null) {
      shown.current = null;
      paint();
      return;
    }

    const next = { lat: riderLat, lng: riderLng };

    // First sighting: appear where you are rather than flying in from a
    // default centre somewhere in the city.
    if (!shown.current) {
      shown.current = next;
      paint();
      return;
    }

    const from = { ...shown.current };
    const started = performance.now();

    const step = (at: number) => {
      const t = Math.min(1, (at - started) / GLIDE_MS);
      // Ease out: a rider decelerating into a position reads as arriving
      // there, where a linear tween reads as a slide that stops dead.
      const eased = 1 - (1 - t) ** 3;
      shown.current = {
        lat: from.lat + (next.lat - from.lat) * eased,
        lng: from.lng + (next.lng - from.lng) * eased,
      };
      paint();
      if (t < 1) glide.current = requestAnimationFrame(step);
    };

    glide.current = requestAnimationFrame(step);
    return () => cancelAnimationFrame(glide.current);
  }, [ready, riderLat, riderLng, paint]);

  // ----------------------------------------------------- the drawn features
  const trailKey = (order?.rider_trail ?? [])
    .map((point) => `${point.lat},${point.lng}`)
    .join("|");
  const accuracy = order?.rider_accuracy_m ?? null;

  const reportedAt = order?.rider_reported_at
    ? Date.parse(order.rider_reported_at)
    : null;
  const stale = reportedAt !== null && now - reportedAt > STALE_AFTER_MS;

  useEffect(() => {
    if (!ready) return;
    const maps = api.current;
    const current = latest.current;
    if (!maps) return;

    const trail = (current?.rider_trail ?? []).map(
      (point) => new maps.LatLng(point.lat, point.lng),
    );
    shapes.current.trail?.setPath(trail);

    const crow: google.maps.LatLng[] = [];
    if (current?.rider_lat != null && current.rider_lng != null) {
      crow.push(new maps.LatLng(current.rider_lat, current.rider_lng));
    }
    if (current?.dest_lat != null && current.dest_lng != null) {
      crow.push(new maps.LatLng(current.dest_lat, current.dest_lng));
    }
    shapes.current.crow?.setPath(crow.length === 2 ? crow : []);

    // ⚠️ THE ACCURACY RING IS IN METRES HERE, NOT PIXELS — a real circle on the
    // ground that grows and shrinks with the zoom, which is the honest drawing
    // of "somewhere in here". It is hidden when the fix is good, because a ring
    // on every fix teaches the diner to ignore the one that matters.
    const ring = shapes.current.accuracy;
    if (ring) {
      const show =
        !stale &&
        accuracy != null &&
        accuracy > 60 &&
        current?.rider_lat != null &&
        current.rider_lng != null;
      ring.setRadius(show ? accuracy! : 0);
      if (show) {
        ring.setCenter(new maps.LatLng(current!.rider_lat!, current!.rider_lng!));
      }
      ring.setVisible(!!show);
    }

    // Which way they are pointing, measured over the last leg of the trail and
    // omitted rather than guessed when there is only one fix.
    const points = current?.rider_trail ?? [];
    const heading =
      points.length >= 2
        ? bearing(points[points.length - 2], points[points.length - 1])
        : null;
    const nub = nodes.current.rider?.querySelector(".track-rider-heading");
    if (nub) {
      if (heading === null || stale) {
        nub.setAttribute("opacity", "0");
      } else {
        nub.setAttribute("opacity", "1");
        nub.setAttribute("transform", `rotate(${heading})`);
      }
    }

    nodes.current.rider
      ?.querySelector(".track-rider")
      ?.classList.toggle("is-stale", stale);
  }, [ready, trailKey, accuracy, stale, riderLat, riderLng]);

  return (
    <div className="track-map">
      <div ref={host} className="track-map-canvas" />
      {!ready && (
        <div className="track-map-empty" aria-hidden="true">
          <div className="track-map-shimmer" />
        </div>
      )}
      {ready && steered && (
        <button type="button" className="track-recentre" onClick={recentre}>
          <svg viewBox="0 0 24 24" aria-hidden="true">
            <path d="M12 8a4 4 0 1 0 0 8 4 4 0 0 0 0-8ZM12 2v3M12 19v3M2 12h3M19 12h3" />
          </svg>
          Recentre
        </button>
      )}

      {ready && (
        <div className="track-map-tools">
          {canExpand && (
            <button
              type="button"
              onClick={toggleExpand}
              aria-label={expanded ? "Leave full screen" : "Full screen"}
            >
              {expanded ? (
                <svg viewBox="0 0 24 24" aria-hidden="true">
                  <path d="M9 4v5H4M15 4v5h5M9 20v-5H4M15 20v-5h5" />
                </svg>
              ) : (
                <svg viewBox="0 0 24 24" aria-hidden="true">
                  <path d="M4 9V4h5M20 9V4h-5M4 15v5h5M20 15v5h-5" />
                </svg>
              )}
            </button>
          )}
          <button type="button" onClick={() => nudgeZoom(1)} aria-label="Zoom in">
            <svg viewBox="0 0 24 24" aria-hidden="true">
              <path d="M12 6v12M6 12h12" />
            </svg>
          </button>
          <button type="button" onClick={() => nudgeZoom(-1)} aria-label="Zoom out">
            <svg viewBox="0 0 24 24" aria-hidden="true">
              <path d="M6 12h12" />
            </svg>
          </button>
        </div>
      )}
    </div>
  );
}
