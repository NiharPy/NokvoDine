"use client";

import { useId, useState } from "react";

import { SERIES_DARK, SERIES_LIGHT } from "./tokens";
import type { TrendSeries } from "@/lib/api";

/**
 * New diners taking up each concept, week by week.
 *
 * ⚠️ FOUR SERIES, AND THAT IS WHERE THE PALETTE STOPS. A fifth slot puts yellow
 * beside orange, which fails the all-pairs separation floor — the API truncates
 * for the same reason, so this cap is not a rendering nicety.
 *
 * ⚠️ EVERY LINE IS DIRECT-LABELLED, WHICH IS OBLIGATORY HERE RATHER THAN NICE.
 * The validator returns a contrast WARN for aqua (2.74) and yellow (2.11)
 * against a white card, and a WARN obligates visible labels or a table view. A
 * legend swatch alone would leave two of four series unidentifiable.
 *
 * ⚠️ AND IT COUNTS FIRST-OBSERVED, NOT LAST. Last-observed would count the same
 * regulars every week and read as growth; this is "how many NEW people started
 * wanting this", which is the number a menu decision turns on.
 */

const W = 720;
const H = 200;
const PAD = { top: 12, right: 96, bottom: 24, left: 32 };

export function TrendLines({ series }: { series: TrendSeries[] }) {
  const gradientId = useId();
  const [hover, setHover] = useState<number | null>(null);

  if (series.length === 0 || series[0].points.length === 0) {
    return (
      <p className="rounded-xl border border-dashed border-black/15 px-4 py-8 text-center text-sm text-neutral-500 dark:border-white/15">
        Not enough history yet — this fills in as new diners arrive.
      </p>
    );
  }

  const weeks = series[0].points.length;
  const max = Math.max(
    1,
    ...series.flatMap((s) => s.points.map((p) => p.diners)),
  );

  const x = (i: number) =>
    PAD.left + (i / Math.max(1, weeks - 1)) * (W - PAD.left - PAD.right);
  const y = (v: number) =>
    PAD.top + (1 - v / max) * (H - PAD.top - PAD.bottom);

  const path = (s: TrendSeries) =>
    s.points.map((p, i) => `${i === 0 ? "M" : "L"}${x(i)},${y(p.diners)}`).join(" ");

  // ⚠️ DIRECT LABELS COLLIDE, AND HERE THEY COLLIDE ALWAYS. Four series that
  // happen to end on the same value land four labels on one baseline —
  // unreadable, and the labels are not optional: the validator's contrast WARN
  // on aqua and yellow means a legend swatch alone would leave two of four
  // series unidentifiable.
  //
  // So they are nudged apart: sorted by where the line actually ends, then
  // pushed down to a minimum gap. The label stays nearest its own line.
  const LABEL_GAP = 14;
  const labels = series
    .slice(0, 4)
    .map((s, i) => ({
      i,
      label: s.concept.label,
      at: y(s.points[s.points.length - 1].diners),
    }))
    .sort((a, b) => a.at - b.at);
  for (let n = 1; n < labels.length; n += 1) {
    const gap = labels[n].at - labels[n - 1].at;
    if (gap < LABEL_GAP) labels[n].at = labels[n - 1].at + LABEL_GAP;
  }
  const labelY = new Map(labels.map((l) => [l.i, l.at]));

  const label = (iso: string) =>
    new Date(iso).toLocaleDateString("en-IN", { day: "numeric", month: "short" });

  return (
    <figure className="rounded-xl border border-black/10 bg-white p-4 dark:border-white/10 dark:bg-neutral-900">
      <svg
        viewBox={`0 0 ${W} ${H}`}
        className="w-full"
        role="img"
        aria-label={`New diners per week for ${series.map((s) => s.concept.label).join(", ")}`}
      >
        <defs>
          {/* The dark steps are their own palette, not an inversion. */}
          <style>{`
            .viz-line-0 { stroke: ${SERIES_LIGHT[0]}; }
            .viz-line-1 { stroke: ${SERIES_LIGHT[1]}; }
            .viz-line-2 { stroke: ${SERIES_LIGHT[2]}; }
            .viz-line-3 { stroke: ${SERIES_LIGHT[3]}; }
            @media (prefers-color-scheme: dark) {
              :root:not([data-theme="light"]) .viz-line-0 { stroke: ${SERIES_DARK[0]}; }
              :root:not([data-theme="light"]) .viz-line-1 { stroke: ${SERIES_DARK[1]}; }
              :root:not([data-theme="light"]) .viz-line-2 { stroke: ${SERIES_DARK[2]}; }
              :root:not([data-theme="light"]) .viz-line-3 { stroke: ${SERIES_DARK[3]}; }
            }
            :root[data-theme="dark"] .viz-line-0 { stroke: ${SERIES_DARK[0]}; }
            :root[data-theme="dark"] .viz-line-1 { stroke: ${SERIES_DARK[1]}; }
            :root[data-theme="dark"] .viz-line-2 { stroke: ${SERIES_DARK[2]}; }
            :root[data-theme="dark"] .viz-line-3 { stroke: ${SERIES_DARK[3]}; }
          `}</style>
        </defs>

        {/* Recessive grid: three lines, hairline, never competing with the data. */}
        {[0, 0.5, 1].map((f) => (
          <line
            key={f}
            x1={PAD.left}
            x2={W - PAD.right}
            y1={y(max * f)}
            y2={y(max * f)}
            className="stroke-black/10 dark:stroke-white/10"
            strokeWidth={1}
          />
        ))}
        <text
          x={PAD.left - 6}
          y={y(max) + 4}
          textAnchor="end"
          className="fill-neutral-400 text-[10px]"
        >
          {max}
        </text>

        {hover !== null && (
          <line
            x1={x(hover)}
            x2={x(hover)}
            y1={PAD.top}
            y2={H - PAD.bottom}
            className="stroke-black/20 dark:stroke-white/25"
            strokeWidth={1}
          />
        )}

        {series.slice(0, 4).map((s, i) => (
          <g key={s.concept.key}>
            <path
              d={path(s)}
              fill="none"
              strokeWidth={2}
              strokeLinecap="round"
              strokeLinejoin="round"
              className={`viz-line-${i}`}
            />
            {/* Direct label at the line's end — obligatory, see above, and
                nudged clear of its neighbours. */}
            <text
              x={W - PAD.right + 8}
              y={(labelY.get(i) ?? y(s.points[s.points.length - 1].diners)) + 4}
              className="fill-neutral-600 text-[11px] dark:fill-neutral-300"
            >
              {s.concept.label}
            </text>
            {hover !== null && (
              <circle
                cx={x(hover)}
                cy={y(s.points[hover].diners)}
                r={4}
                className={`viz-line-${i}`}
                strokeWidth={2}
                fill="currentColor"
              />
            )}
          </g>
        ))}

        {/* Hit targets wider than the marks. */}
        {Array.from({ length: weeks }, (_, i) => (
          <rect
            key={i}
            x={x(i) - (W - PAD.left - PAD.right) / weeks / 2}
            y={0}
            width={(W - PAD.left - PAD.right) / weeks}
            height={H}
            fill="transparent"
            onMouseEnter={() => setHover(i)}
            onMouseLeave={() => setHover(null)}
          />
        ))}

        <text x={PAD.left} y={H - 6} className="fill-neutral-400 text-[10px]">
          {label(series[0].points[0].week)}
        </text>
        <text
          x={W - PAD.right}
          y={H - 6}
          textAnchor="end"
          className="fill-neutral-400 text-[10px]"
        >
          {label(series[0].points[weeks - 1].week)}
        </text>
      </svg>

      <figcaption className="mt-2 text-xs text-neutral-500">
        {hover === null ? (
          <>New diners per week, complete weeks only. Hover for a week.</>
        ) : (
          <span className="tabular-nums">
            {label(series[0].points[hover].week)} ·{" "}
            {series
              .slice(0, 4)
              .map((s) => `${s.concept.label} ${s.points[hover].diners}`)
              .join(" · ")}
          </span>
        )}
      </figcaption>
    </figure>
  );
}
