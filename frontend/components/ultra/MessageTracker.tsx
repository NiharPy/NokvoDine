"use client";

import { useEffect, useState } from "react";

import { SERIES_DARK, SERIES_LIGHT } from "@/components/charts/tokens";
import {
  ApiError,
  MESSAGE_CATEGORIES,
  ultraMessages,
  type MessageCategory,
  type MessageUsage,
} from "@/lib/api";

/**
 * WhatsApp messages by Meta's four categories, across every restaurant.
 *
 * ⚠️ THESE NUMBERS ARE META'S, NOT OURS. The backend records
 * `pricing.category` off the delivery-status webhook rather than classifying at
 * send time, because the category that gets BILLED turns on facts the send path
 * does not hold — see `backend/app/models/message_usage.py`. This tab is
 * therefore reconcilable against a WhatsApp invoice, and that is the whole
 * point of it.
 *
 * ⚠️ SENT AND BILLABLE ARE TWO NUMBERS, SHOWN AS TWO NUMBERS. Service
 * conversations are free and free entry points exist, so a tile that showed
 * only a count would be answering the wrong question for the one category that
 * is usually the largest.
 *
 * ⚠️ FOUR CATEGORIES IS EXACTLY WHERE THE PALETTE STOPS, which is a lucky fit
 * rather than a design: `components/charts/tokens.ts` documents why slot five
 * puts yellow beside orange and fails the separation floor. `unknown` is
 * therefore NOT given a fifth hue — it is drawn in neutral grey, because it is
 * the absence of a category rather than another one.
 */

//: Fixed order, never cycled, and the colour follows the CATEGORY rather than
//: its rank in the list — filtering to a shorter range must not repaint them.
const SLOT: Record<MessageCategory, number> = {
  service: 0,
  marketing: 1,
  utility: 2,
  authentication: 3,
};

const LABEL: Record<MessageCategory, string> = {
  service: "Service",
  marketing: "Marketing",
  utility: "Utility",
  authentication: "Authentication",
};

/** What each category IS, because nobody should have to remember Meta's rules. */
const MEANING: Record<MessageCategory, string> = {
  service: "Replies inside the 24-hour customer service window",
  marketing: "Promotions, offers, anything asking for attention",
  utility: "Order updates a diner is expecting",
  authentication: "Sign-in codes",
};

const RANGES = [7, 30, 90] as const;

const W = 720;
const H = 190;
const PAD = { top: 12, right: 12, bottom: 26, left: 40 };

/** Stack order, bottom to top. The catch-all sits on top where it is visible. */
const STACK = [...MESSAGE_CATEGORIES, "unknown"] as const;
type StackKey = (typeof STACK)[number];

export default function MessageTracker() {
  const [days, setDays] = useState<number>(30);
  const [data, setData] = useState<MessageUsage | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [hover, setHover] = useState<number | null>(null);

  // ⚠️ NOTHING IS SET SYNCHRONOUSLY IN HERE. Clearing the error on the way in
  // reads more naturally and is a lint error under this React version — it
  // cascades a render on every range change. Both states are settled together
  // when the answer arrives instead, which also means a slow range switch keeps
  // showing the previous range rather than blanking to a spinner.
  useEffect(() => {
    let live = true;
    ultraMessages(days)
      .then((body) => {
        if (!live) return;
        setData(body);
        setError(null);
        // The hovered column belongs to the range that was on screen. A
        // shorter range can have fewer days than the index it is holding.
        setHover(null);
      })
      .catch((err) => {
        if (!live) return;
        setData(null);
        setError(
          err instanceof ApiError ? err.message : "Could not load messages.",
        );
      });
    return () => {
      live = false;
    };
  }, [days]);

  return (
    <div className="space-y-6">
      {error && <p className="text-sm text-red-600 dark:text-red-400">{error}</p>}

      {/* Filters in one row above everything they filter. */}
      <div className="flex flex-wrap items-center gap-2">
        {RANGES.map((r) => (
          <button
            key={r}
            onClick={() => setDays(r)}
            className={`rounded-full border px-3 py-1 text-sm transition ${
              days === r
                ? "border-neutral-900 bg-neutral-900 text-white dark:border-white dark:bg-white dark:text-neutral-900"
                : "border-black/15 text-neutral-600 hover:border-black/30 dark:border-white/15 dark:text-neutral-400 dark:hover:border-white/30"
            }`}
          >
            Last {r} days
          </button>
        ))}
        {data && (
          <p className="ml-auto text-sm text-neutral-500">
            <span className="font-medium text-neutral-900 dark:text-neutral-100 tabular-nums">
              {data.total.toLocaleString()}
            </span>{" "}
            messages ·{" "}
            <span className="font-medium text-neutral-900 dark:text-neutral-100 tabular-nums">
              {data.billable.toLocaleString()}
            </span>{" "}
            billable
          </p>
        )}
      </div>

      <Palette />
      {data && <Tiles data={data} />}
      {data && (
        <Stacked data={data} hover={hover} onHover={setHover} />
      )}
      {data && data.unclassified > 0 && (
        <p className="rounded-lg border border-amber-500/30 bg-amber-500/5 px-3 py-2 text-sm text-neutral-700 dark:text-neutral-300">
          <strong className="font-medium">
            {data.unclassified.toLocaleString()} unclassified
          </strong>{" "}
          — the provider sent no pricing block with these delivery statuses, so
          Meta never told us which category they were. A number that climbs here
          means the tracker is going blind, not that messaging is quiet.
        </p>
      )}
      {data && <ByRestaurant rows={data.by_restaurant} />}

      {!data && !error && (
        <p className="text-sm text-neutral-500">Loading…</p>
      )}
    </div>
  );
}

/**
 * One tile per category.
 *
 * ⚠️ THESE ARE ALSO THE CHART'S DIRECT LABELS. The palette validator returns a
 * contrast WARN for two of the four slots on a light surface, and a WARN
 * obligates visible labels or a table view rather than a legend swatch alone.
 * Each tile carries the swatch, the name AND the number, so identity never
 * rests on hue — see `components/charts/tokens.ts`.
 */
function Tiles({ data }: { data: MessageUsage }) {
  return (
    <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
      {data.totals.map((t) => (
        <div
          key={t.category}
          className="rounded-xl border border-black/10 bg-white p-4 dark:border-white/10 dark:bg-neutral-900"
        >
          <div className="flex items-center gap-2">
            <span
              aria-hidden
              className={`size-2.5 shrink-0 rounded-sm viz-fill-${SLOT[t.category]}`}
            />
            <span className="text-sm font-medium">{LABEL[t.category]}</span>
          </div>
          <p className="mt-2 text-2xl font-semibold tabular-nums">
            {t.messages.toLocaleString()}
          </p>
          <p className="mt-1 text-xs text-neutral-500 tabular-nums">
            {t.billable.toLocaleString()} billable
            {t.failed > 0 && ` · ${t.failed.toLocaleString()} failed`}
          </p>
          <p className="mt-2 text-xs leading-snug text-neutral-500">
            {MEANING[t.category]}
          </p>
        </div>
      ))}
    </div>
  );
}

/**
 * Every message sent per day, split by category.
 *
 * Stacked rather than grouped because the question the tab is opened with is
 * "how much are we sending, and what of" — the total per day is the headline
 * and the split is the detail, which is the one thing a stack does better than
 * anything else.
 */
function Stacked({
  data,
  hover,
  onHover,
}: {
  data: MessageUsage;
  hover: number | null;
  onHover: (i: number | null) => void;
}) {
  const days = data.daily;

  if (days.length === 0) {
    return (
      <p className="rounded-xl border border-dashed border-black/15 px-4 py-8 text-center text-sm text-neutral-500 dark:border-white/15">
        No messages in this window. This fills in as restaurants start talking
        to diners.
      </p>
    );
  }

  const totalOf = (d: (typeof days)[number]) =>
    STACK.reduce((sum, key) => sum + (d[key] ?? 0), 0);
  const max = Math.max(1, ...days.map(totalOf));

  const plotW = W - PAD.left - PAD.right;
  const plotH = H - PAD.top - PAD.bottom;
  const slot = plotW / days.length;
  // Thin marks. A capped width stops three days of data rendering as three
  // billboards, which reads as a different chart entirely.
  const barW = Math.min(28, Math.max(3, slot * 0.62));
  const x = (i: number) => PAD.left + i * slot + (slot - barW) / 2;
  const y = (v: number) => PAD.top + (1 - v / max) * plotH;

  // A 2px surface gap between stacked segments, which is what keeps two
  // adjacent hues legible for a reader who cannot tell them apart by colour.
  const GAP = 2;

  const label = (iso: string) =>
    new Date(iso).toLocaleDateString("en-IN", { day: "numeric", month: "short" });

  const ticks = [0, 0.5, 1].map((f) => Math.round(max * f));

  return (
    <figure className="relative rounded-xl border border-black/10 bg-white p-4 dark:border-white/10 dark:bg-neutral-900">
      <figcaption className="mb-2 text-sm font-medium">
        Messages per day, by category
      </figcaption>

      <div className="relative">
      <svg
        viewBox={`0 0 ${W} ${H}`}
        className="w-full"
        role="img"
        aria-label={`Messages per day for the last ${data.days} days, split into service, marketing, utility and authentication`}
        onMouseLeave={() => onHover(null)}
      >
        {/* Recessive grid: three hairlines, never competing with the data. */}
        {ticks.map((t) => (
          <g key={t}>
            <line
              x1={PAD.left}
              x2={W - PAD.right}
              y1={y(t)}
              y2={y(t)}
              className="stroke-black/10 dark:stroke-white/10"
              strokeWidth={1}
            />
            <text
              x={PAD.left - 6}
              y={y(t) + 4}
              textAnchor="end"
              className="fill-neutral-500 text-[10px] tabular-nums"
            >
              {t}
            </text>
          </g>
        ))}

        {days.map((d, i) => {
          let cursor = 0;
          const segments = STACK.map((key) => {
            const value = d[key] ?? 0;
            if (value === 0) return null;
            const bottom = y(cursor);
            cursor += value;
            const top = y(cursor);
            return { key, top, bottom, value };
          }).filter(Boolean) as {
            key: StackKey;
            top: number;
            bottom: number;
            value: number;
          }[];

          return (
            <g key={d.day} opacity={hover === null || hover === i ? 1 : 0.45}>
              {segments.map((s, n) => {
                const isTop = n === segments.length - 1;
                const height = Math.max(1, s.bottom - s.top - (isTop ? 0 : GAP));
                return (
                  <rect
                    key={s.key}
                    x={x(i)}
                    y={s.top}
                    width={barW}
                    height={height}
                    // 4px rounded data-end on the top of the stack only; every
                    // segment below is anchored, not an end.
                    rx={isTop ? Math.min(4, barW / 2) : 0}
                    className={
                      s.key === "unknown"
                        ? "fill-neutral-400 dark:fill-neutral-600"
                        : `viz-fill-${SLOT[s.key as MessageCategory]}`
                    }
                  />
                );
              })}
            </g>
          );
        })}

        {/* Hit targets wider than the marks, so a 3px bar is still hoverable. */}
        {days.map((d, i) => (
          <rect
            key={`hit-${d.day}`}
            x={PAD.left + i * slot}
            y={PAD.top}
            width={slot}
            height={plotH}
            fill="transparent"
            onMouseEnter={() => onHover(i)}
          />
        ))}

        {/* First and last only. A label under every bar is a smear at 90 days. */}
        {[0, days.length - 1].map((i) => (
          <text
            key={`tick-${i}`}
            x={x(i) + barW / 2}
            y={H - 8}
            textAnchor={i === 0 ? "start" : "end"}
            className="fill-neutral-500 text-[10px]"
          >
            {label(days[i].day)}
          </text>
        ))}
      </svg>

      {hover !== null && days[hover] && (
        <div
          className="pointer-events-none absolute top-2 z-10 min-w-44 -translate-x-1/2 rounded-lg border border-black/10 bg-white p-2.5 text-xs shadow-lg dark:border-white/15 dark:bg-neutral-800"
          style={{
            // Clamped, so the first and last columns' tooltips stay on the card
            // instead of hanging off the edge of it.
            left: `${Math.min(88, Math.max(12, ((PAD.left + hover * slot + slot / 2) / W) * 100))}%`,
          }}
        >
          <p className="mb-1.5 font-medium">
            {new Date(days[hover].day).toLocaleDateString("en-IN", {
              day: "numeric",
              month: "short",
              year: "numeric",
            })}
          </p>
          {STACK.map((key) => {
            const value = days[hover][key] ?? 0;
            if (value === 0) return null;
            return (
              <p key={key} className="flex items-center gap-2 py-0.5">
                <span
                  aria-hidden
                  className={`size-2 shrink-0 rounded-sm ${
                    key === "unknown"
                      ? "bg-neutral-400 dark:bg-neutral-600"
                      : `viz-fill-${SLOT[key as MessageCategory]}`
                  }`}
                />
                <span className="text-neutral-600 dark:text-neutral-400">
                  {key === "unknown" ? "Unclassified" : LABEL[key]}
                </span>
                <span className="ml-auto font-medium tabular-nums">
                  {value.toLocaleString()}
                </span>
              </p>
            );
          })}
        </div>
      )}
      </div>
    </figure>
  );
}

/**
 * Who is sending what.
 *
 * ⚠️ THE CROSS-TENANT READ IS THE REASON THIS TAB LIVES IN /ultra. A superadmin
 * can see one restaurant's console; only an ultraadmin can see every
 * restaurant's spend beside each other, which is the difference between
 * operating the platform and overseeing it.
 *
 * It is also the TABLE VIEW the contrast WARN on the palette obliges — every
 * number here is readable with no colour at all.
 */
function ByRestaurant({ rows }: { rows: MessageUsage["by_restaurant"] }) {
  if (rows.length === 0) return null;

  return (
    <div className="overflow-x-auto">
      <table className="w-full min-w-[46rem] text-sm">
        <caption className="sr-only">
          WhatsApp messages by restaurant and category
        </caption>
        <thead className="text-left text-xs uppercase tracking-wide text-neutral-500">
          <tr>
            <th className="pb-2 pr-4 font-medium">Restaurant</th>
            {MESSAGE_CATEGORIES.map((c) => (
              <th key={c} className="pb-2 pr-4 text-right font-medium">
                {LABEL[c]}
              </th>
            ))}
            <th className="pb-2 pr-4 text-right font-medium">Total</th>
            <th className="pb-2 text-right font-medium">Billable</th>
          </tr>
        </thead>
        <tbody>
          {rows.map((r) => (
            <tr
              key={r.restaurant_id ?? "platform"}
              className="border-t border-black/5 dark:border-white/5"
            >
              <td className="py-2.5 pr-4">
                {r.restaurant_id === null ? (
                  <>
                    <span className="font-medium">{r.name}</span>
                    <span className="block text-xs text-neutral-500">
                      Sign-in codes and anything else NOKVO sends itself
                    </span>
                  </>
                ) : (
                  <>
                    <a
                      href={`/admin/restaurants/${r.restaurant_id}`}
                      className="font-medium underline underline-offset-2"
                    >
                      {r.name}
                    </a>
                    {r.slug && (
                      <span className="block text-xs text-neutral-500">
                        {r.slug}
                      </span>
                    )}
                  </>
                )}
              </td>
              {MESSAGE_CATEGORIES.map((c) => (
                <td key={c} className="py-2.5 pr-4 text-right tabular-nums">
                  {r[c].toLocaleString()}
                </td>
              ))}
              <td className="py-2.5 pr-4 text-right font-medium tabular-nums">
                {r.total.toLocaleString()}
              </td>
              <td className="py-2.5 text-right tabular-nums">
                {r.billable.toLocaleString()}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

/**
 * The four series colours, as classes.
 *
 * ⚠️ THE DARK STEPS ARE THEIR OWN PALETTE, NOT AN INVERSION — an automatic flip
 * lands outside the dark lightness band and fails contrast. Same block, same
 * reasoning and same source of truth as `components/charts/TrendLines.tsx`.
 */
function Palette() {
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
