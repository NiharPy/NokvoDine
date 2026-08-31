"use client";

import { STATUS } from "./tokens";
import type { ConceptGap } from "@/lib/api";

/**
 * Demand set against menu coverage — the two-hop question the graph exists for.
 *
 * ⚠️ ONE MEASURE GETS THE AXIS. Diners and dishes are different units, and
 * putting both on one bar axis is the dual-axis mistake — the single most common
 * charting error, and one that makes the reader compare two things that cannot
 * be compared. Diners get the bars; dishes get a number and a state.
 *
 * ⚠️ AND THE STATE IS NEVER COLOUR ALONE. "No dish" carries the word as well as
 * the hue, because the status orange sits at 2.57:1 on a white card by design.
 *
 * Bars are scaled against the top concept, not the total — the same choice the
 * top-items list already makes, for the same reason: the point is relative
 * ranking, and a share-of-total scale flattens everything.
 */
export function GapBars({
  gaps,
  minCohort,
}: {
  gaps: ConceptGap[];
  minCohort: number;
}) {
  const max = gaps.reduce((m, g) => Math.max(m, g.diners), 0);

  if (gaps.length === 0) {
    return (
      <p className="rounded-xl border border-dashed border-black/15 px-4 py-8 text-center text-sm text-neutral-500 dark:border-white/15">
        Nothing yet. Your diners&rsquo; tastes build up as they order and talk to
        the bot.
      </p>
    );
  }

  return (
    <ul className="space-y-3 rounded-xl border border-black/10 bg-white p-4 dark:border-white/10 dark:bg-neutral-900">
      {gaps.map((gap) => {
        const uncovered = gap.dishes === 0;
        return (
          <li key={gap.concept.key} className="group">
            <div className="flex items-baseline justify-between gap-3 text-sm">
              <span className="font-medium">
                {gap.concept.label}
                <span className="ml-2 text-xs font-normal text-neutral-400">
                  {gap.concept.node_type.replace("_", " ")}
                </span>
              </span>

              <span className="shrink-0 tabular-nums text-neutral-500">
                {gap.suppressed ? (
                  <span
                    title={`Fewer than ${minCohort} diners — too few to show`}
                    className="text-neutral-400"
                  >
                    too few diners yet
                  </span>
                ) : (
                  <>
                    {gap.diners} diner{gap.diners === 1 ? "" : "s"}
                    {" · "}
                    {uncovered ? (
                      <span
                        className="font-medium"
                        style={{ color: STATUS.serious }}
                      >
                        ⚠ no dish
                      </span>
                    ) : (
                      <>
                        {gap.dishes} dish{gap.dishes === 1 ? "" : "es"}
                      </>
                    )}
                  </>
                )}
              </span>
            </div>

            <div
              className="mt-1.5 h-1.5 overflow-hidden rounded-full bg-black/5 dark:bg-white/10"
              role="presentation"
            >
              {/* Covered concepts take the ink colour; uncovered ones the
                  status hue. That is the only place colour carries meaning
                  here, and it is doubled by the "no dish" label above. */}
              <div
                className={
                  uncovered
                    ? "h-full rounded-full"
                    : "h-full rounded-full bg-neutral-900 dark:bg-white"
                }
                style={{
                  width: `${max ? (gap.diners / max) * 100 : 0}%`,
                  background: uncovered ? STATUS.serious : undefined,
                }}
              />
            </div>
          </li>
        );
      })}
    </ul>
  );
}
