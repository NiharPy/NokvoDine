"use client";

import type { ConceptDemand, TasteNodeType } from "@/lib/api";

/**
 * Your diners' tastes, as small multiples — one panel per concept family.
 *
 * ⚠️ SMALL MULTIPLES RATHER THAN ONE GROUPED CHART, and the reason is colour.
 * Eight node types on one chart needs eight categorical hues, and past four the
 * palette stops being separable for a colourblind reader. Faceting makes every
 * panel a SINGLE series, which needs no legend, no hue at all, and no CVD
 * question — the family name is the title.
 *
 * ⚠️ THE WHOLE DISTRIBUTION IS SHOWN WITHIN A FAMILY. `profile_for` collapses
 * diet and spice to one winner per diner; across diners the split between them
 * is the entire question, so nothing is collapsed here.
 */

const FAMILY_LABEL: Record<TasteNodeType, string> = {
  diet: "Diet",
  spice_level: "Spice",
  cuisine: "Cuisine",
  dish_concept: "Dishes",
  ingredient: "Ingredients",
  attribute: "Style",
  price_band: "Price",
  allergen: "Allergen",
};

/** The order a kitchen would ask these questions in. */
const ORDER: TasteNodeType[] = [
  "diet",
  "spice_level",
  "ingredient",
  "dish_concept",
  "attribute",
  "cuisine",
  "price_band",
];

export function ConceptPanels({
  demand,
  minCohort,
}: {
  demand: ConceptDemand[];
  minCohort: number;
}) {
  const families = ORDER.map((type) => ({
    type,
    rows: demand
      .filter((d) => d.concept.node_type === type && !d.suppressed)
      .slice(0, 5),
  })).filter((f) => f.rows.length > 0);

  if (families.length === 0) {
    return (
      <p className="rounded-xl border border-dashed border-black/15 px-4 py-8 text-center text-sm text-neutral-500 dark:border-white/15">
        No concept has {minCohort} diners behind it yet.
      </p>
    );
  }

  return (
    <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-3">
      {families.map(({ type, rows }) => {
        const max = rows.reduce((m, r) => Math.max(m, r.diners), 0);
        return (
          <section
            key={type}
            className="rounded-xl border border-black/10 bg-white p-4 dark:border-white/10 dark:bg-neutral-900"
          >
            <h3 className="text-xs font-semibold uppercase tracking-wide text-neutral-500">
              {FAMILY_LABEL[type]}
            </h3>
            <ul className="mt-3 space-y-2">
              {rows.map((row) => (
                <li key={row.concept.key}>
                  <div className="flex items-baseline justify-between gap-2 text-sm">
                    <span className="truncate">{row.concept.label}</span>
                    <span className="shrink-0 tabular-nums text-neutral-500">
                      {row.diners}
                      {row.avoiders > 0 && (
                        <span
                          className="ml-1.5 text-xs text-neutral-400"
                          title={`${row.avoiders} avoid it`}
                        >
                          −{row.avoiders}
                        </span>
                      )}
                    </span>
                  </div>
                  <div
                    className="mt-1 h-1 overflow-hidden rounded-full bg-black/5 dark:bg-white/10"
                    role="presentation"
                  >
                    <div
                      className="h-full rounded-full bg-neutral-900 dark:bg-white"
                      style={{ width: `${max ? (row.diners / max) * 100 : 0}%` }}
                    />
                  </div>
                </li>
              ))}
            </ul>
          </section>
        );
      })}
    </div>
  );
}
