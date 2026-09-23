/**
 * The shapes on the map, in one place.
 *
 * ⚠️ TWO MAPS DRAW THESE AND THEY MUST NOT DIVERGE. `GoogleLiveMap` builds them
 * imperatively as DOM inside a Google overlay; `LiveMap` — the static fallback
 * — renders the same geometry as JSX over a proxied PNG. A diner whose
 * interactive map fails mid-delivery drops onto the other one, and a rider who
 * changes shape at that moment reads as a different page having loaded.
 *
 * The coordinate system is a 48×48 box centred on (0, 0), which is the point
 * being marked. Both callers place that centre and neither scales it: a marker
 * that grows with zoom stops being a marker and becomes a region.
 */

/** Half the box. Every marker's `<svg>` is this wide and this tall. */
export const MARKER_BOX = 48;
export const MARKER_VIEWBOX = "-24 -24 48 48";

/** The door: a ringed disc with a house in it. The one the diner is looking
 *  for, and the only marker that earns a glyph — `LiveMap` argues why. */
export const DOOR_RING = 11;
export const DOOR_GLYPH = "M-4.6 0.4 L0 -4.2 L4.6 0.4 M-3.1 -0.9 V4.4 H3.1 V-0.9";

/** The kitchen: a ringed dot, no glyph. At eighteen pixels a chef's hat
 *  resolves to three grey specks and reads as damage on the map. */
export const KITCHEN_RING = 7.5;

/** The rider. A disc with a bright core, a pulse, and a nub pointing the way
 *  they are travelling. */
export const RIDER_DISC = 9;
export const RIDER_CORE = 3.2;
export const RIDER_PULSE = 12;
export const RIDER_HEADING = "M0 -20 L5.4 -11.4 L-5.4 -11.4 Z";

/** An `<svg>` wrapper for the imperative map, centred on its own point. */
export function markerSvg(inner: string, extraClass = ""): string {
  return (
    `<svg class="track-marker ${extraClass}" width="${MARKER_BOX}" ` +
    `height="${MARKER_BOX}" viewBox="${MARKER_VIEWBOX}" aria-hidden="true">` +
    inner +
    `</svg>`
  );
}

export const DOOR_SVG = markerSvg(
  `<circle class="track-pin-disc" r="${DOOR_RING}"/>` +
    `<path class="track-pin-glyph" d="${DOOR_GLYPH}"/>`,
  "track-pin track-pin-door",
);

export const KITCHEN_SVG = markerSvg(
  `<circle class="track-pin-disc" r="${KITCHEN_RING}"/>`,
  "track-pin track-pin-kitchen",
);

export const RIDER_SVG = markerSvg(
  `<path class="track-rider-heading" d="${RIDER_HEADING}"/>` +
    `<circle class="track-rider-pulse" r="${RIDER_PULSE}"/>` +
    `<circle class="track-rider-dot" r="${RIDER_DISC}"/>` +
    `<circle class="track-rider-core" r="${RIDER_CORE}"/>`,
  "track-rider",
);
