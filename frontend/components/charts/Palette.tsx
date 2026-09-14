"use client";

import { SERIES_DARK, SERIES_LIGHT } from "@/components/charts/tokens";

/**
 * The series colours, as classes.
 *
 * ⚠️ THE DARK STEPS ARE THEIR OWN PALETTE, NOT AN INVERSION — an automatic flip
 * lands outside the dark lightness band and fails contrast. Same reasoning and
 * same source of truth as `components/charts/TrendLines.tsx`.
 *
 * ⚠️ IT LIVES HERE RATHER THAN INSIDE ONE TAB BECAUSE `viz-fill-*` IS BUILT BY
 * INTERPOLATION. Tailwind cannot see `viz-fill-${slot}` to generate it, so
 * these rules are the only thing that makes those classes exist at all — and
 * while this block sat inside `MessageTracker`, any OTHER chart using the same
 * classes rendered with no fill whenever the Messages tab was not the one on
 * screen. A shared class needs a shared definition.
 */
export default function Palette() {
  return (
    <style>{`
      ${SERIES_LIGHT.map((c, i) => `.viz-fill-${i} { fill: ${c}; background-color: ${c}; }`).join("\n")}
      @media (prefers-color-scheme: dark) {
        ${SERIES_DARK.map((c, i) => `:root:not([data-theme="light"]) .viz-fill-${i} { fill: ${c}; background-color: ${c}; }`).join("\n")}
      }
      ${SERIES_DARK.map((c, i) => `:root[data-theme="dark"] .viz-fill-${i} { fill: ${c}; background-color: ${c}; }`).join("\n")}
    `}</style>
  );
}
