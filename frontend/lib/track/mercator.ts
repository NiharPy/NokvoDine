/**
 * Where a coordinate lands on the basemap.
 *
 * ⚠️ THIS IS THE SAME PROJECTION AS `backend/app/self_delivery/mapframe.py`,
 * AND THE TWO MUST NOT DRIFT. The server picks the frame and renders the
 * streets; this places the rider on them. A disagreement of one line of algebra
 * does not fail loudly — it silently puts somebody's dinner in the wrong
 * street, which is worse than showing no map at all. Both files carry this
 * warning; change them together or change neither.
 */

import type { MapFrame, TrackPoint } from "@/lib/api";

/** Web Mercator's logical tile size. The PNG is fetched at `scale=2`, which
 *  doubles the pixels and not the area — the projection is unaffected. */
const TILE = 256;

/** Mercator is undefined at the poles; Google clamps here and so do we. */
const MAX_LAT = 85.05112878;

export type Point = { x: number; y: number };

function world(zoom: number): number {
  return TILE * 2 ** zoom;
}

/** Latitude/longitude to world pixels at `zoom`. Origin is the top left. */
export function project(lat: number, lng: number, zoom: number): Point {
  const clamped = Math.max(-MAX_LAT, Math.min(MAX_LAT, lat));
  const size = world(zoom);
  return {
    x: ((lng + 180) / 360) * size,
    // `asinh(tan φ)` rather than the log-tangent form: the same number, and it
    // keeps its precision near the equator, which is where much of India is.
    y: ((1 - Math.asinh(Math.tan((clamped * Math.PI) / 180)) / Math.PI) / 2) * size,
  };
}

/**
 * Where a coordinate sits inside the frame, in CSS pixels from its top left.
 *
 * Returned whether or not it is inside: a marker just off the edge is still
 * worth knowing about — `contains` is the separate question, and the caller
 * asks it when it matters.
 */
export function place(frame: MapFrame, lat: number, lng: number): Point {
  const centre = project(frame.center_lat, frame.center_lng, frame.zoom);
  const point = project(lat, lng, frame.zoom);
  return {
    x: point.x - centre.x + frame.width / 2,
    y: point.y - centre.y + frame.height / 2,
  };
}

/**
 * Whether a point is comfortably inside the frame, with `inset` px to spare.
 *
 * ⚠️ THE HYSTERESIS THAT KEEPS THE BASEMAP STILL. The server offers a frame on
 * every update; adopting each one would refetch the image every time the rider
 * crossed a grid line, which is the flicker this whole design removed. The page
 * keeps the frame it has for as long as everything it must draw is still well
 * inside it, and takes the server's only when something is not.
 */
export function contains(
  frame: MapFrame,
  lat: number,
  lng: number,
  inset = 44,
): boolean {
  const { x, y } = place(frame, lat, lng);
  return (
    x >= inset &&
    y >= inset &&
    x <= frame.width - inset &&
    y <= frame.height - inset
  );
}

/**
 * Compass bearing from one point to the next, in degrees clockwise from north.
 *
 * Used to turn the rider's marker so it faces where they are going. A marker
 * that points the wrong way is worse than one that points nowhere, so callers
 * pass `null` through when there is no previous point to measure from.
 */
export function bearing(from: TrackPoint, to: TrackPoint): number | null {
  const φ1 = (from.lat * Math.PI) / 180;
  const φ2 = (to.lat * Math.PI) / 180;
  const Δλ = ((to.lng - from.lng) * Math.PI) / 180;

  const y = Math.sin(Δλ) * Math.cos(φ2);
  const x =
    Math.cos(φ1) * Math.sin(φ2) - Math.sin(φ1) * Math.cos(φ2) * Math.cos(Δλ);

  // Two fixes from the same spot have no direction. GPS noise at a traffic
  // light would otherwise spin the marker on every ping.
  if (Math.abs(y) < 1e-12 && Math.abs(x) < 1e-12) return null;
  return ((Math.atan2(y, x) * 180) / Math.PI + 360) % 360;
}

/** Straight-line metres between two coordinates. Small distances only — this
 *  is for "has the rider actually moved", not for navigation. */
export function metresBetween(
  a: { lat: number; lng: number },
  b: { lat: number; lng: number },
): number {
  const R = 6371008.8;
  const φ1 = (a.lat * Math.PI) / 180;
  const φ2 = (b.lat * Math.PI) / 180;
  const Δφ = φ2 - φ1;
  const Δλ = ((b.lng - a.lng) * Math.PI) / 180;
  const h =
    Math.sin(Δφ / 2) ** 2 +
    Math.cos(φ1) * Math.cos(φ2) * Math.sin(Δλ / 2) ** 2;
  return 2 * R * Math.asin(Math.sqrt(h));
}
