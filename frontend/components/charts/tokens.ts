/**
 * Chart colour, as roles rather than hex.
 *
 * ⚠️ VALIDATED, NOT EYEBALLED. These are slots 1–4 of the reference categorical
 * palette, run through the six-check validator in both modes:
 *
 *     light  worst adjacent CVD ΔE 9.1 · normal-vision ΔE 22.9   PASS
 *     dark   worst adjacent CVD ΔE 8.4 · normal-vision ΔE 19.8   PASS
 *
 * The light run returns a contrast WARN for aqua (2.74) and yellow (2.11)
 * against a white card. That is not dismissable: it obligates **visible direct
 * labels**, which is why `TrendLines` labels every series at its end rather than
 * relying on a legend swatch.
 *
 * ⚠️ FOUR SERIES IS THE CAP. A fifth slot puts yellow beside orange, which fails
 * the all-pairs floors. The API truncates to four for the same reason — this is
 * not a rendering nicety, it is where the palette stops being separable.
 *
 * ⚠️ THE DARK VALUES ARE STEPPED FOR THE DARK SURFACE, not inverted. An
 * automatic flip lands outside the dark lightness band and fails contrast.
 */
export const SERIES_LIGHT = ["#2a78d6", "#eb6834", "#1baf7a", "#eda100"] as const;
export const SERIES_DARK = ["#3987e5", "#d95926", "#199e70", "#c98500"] as const;

/**
 * Sequential, one hue light→dark, for the heat grid.
 *
 * ⚠️ ONE HUE. A rainbow ramp encodes magnitude as hue, which nobody can order by
 * eye and which breaks entirely under CVD. The lightest step means "near zero".
 */
export const SEQUENTIAL = [
  "#cde2fb",
  "#9ec5f4",
  "#6da7ec",
  "#3987e5",
  "#256abf",
  "#184f95",
] as const;

/**
 * Status, fixed and never themed.
 *
 * ⚠️ NEVER COLOUR ALONE. `serious` is 2.57 against a light surface by design —
 * the mitigation is that every use ships an icon and a label beside it, so the
 * meaning survives for a reader who cannot see the hue at all.
 */
export const STATUS = {
  serious: "#ec835a",
  critical: "#d03b3b",
  good: "#0ca30c",
} as const;

/** Where a value sits in the sequential ramp, given the maximum on the chart. */
export function rampStep(value: number, max: number): string {
  if (max <= 0 || value <= 0) return "transparent";
  const index = Math.min(
    SEQUENTIAL.length - 1,
    Math.floor((value / max) * SEQUENTIAL.length),
  );
  return SEQUENTIAL[index];
}
