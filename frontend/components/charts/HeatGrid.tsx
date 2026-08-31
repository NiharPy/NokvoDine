"use client";

import { rampStep } from "./tokens";
import type { Concept, DishConcepts } from "@/lib/api";

/**
 * Dishes against the concepts they carry, shaded by how many diners want each.
 *
 * ⚠️ THE RIGHT FORM FOR A MATRIX OF ONE MAGNITUDE, and the ramp is ONE HUE
 * light→dark. A rainbow would encode magnitude as hue, which nobody can order by
 * eye and which collapses entirely under colour-vision deficiency. The lightest
 * step means "near zero".
 *
 * ⚠️ AND THE NUMBER IS IN THE CELL. Sequential shading is hard to read precisely
 * — that is inherent to the form, not a flaw in the ramp — so every cell carries
 * its value as text. That also satisfies the contrast-relief rule without a
 * separate table.
 *
 * This is the bridge between the top-items list, which says what sold, and the
 * graph, which says why: a dish loaded with wanted concepts that is NOT selling
 * is a listing problem rather than a menu one.
 */
export function HeatGrid({
  dishes,
  columns,
}: {
  dishes: DishConcepts[];
  /** Chosen server-side, by demand. See `grid_columns`. */
  columns: Concept[];
}) {
  if (dishes.length === 0) {
    return (
      <p className="rounded-xl border border-dashed border-black/15 px-4 py-8 text-center text-sm text-neutral-500 dark:border-white/15">
        Your menu hasn&rsquo;t been mapped onto the taste vocabulary yet.
      </p>
    );
  }

  // Defensive: an older response, or one from a server that has not restarted,
  // carries no `grid`. Falling back to the concepts on the dishes themselves
  // renders a worse grid rather than a crashed page.
  const cols =
    columns.length > 0
      ? columns
      : [
          ...new Map(
            dishes.flatMap((d) => d.cells.map((c) => [c.concept.key, c.concept])),
          ).values(),
        ].slice(0, 8);

  // ⚠️ TWO NODES CAN SHARE A LABEL. `hot` (spice level) and `spicy`
  // (attribute) both read "spicy", and in a grid — unlike the family panels,
  // where the heading disambiguates — they land as two identical column
  // headers. The family is appended only where a label actually collides, so
  // the common case stays clean.
  const seenLabels = new Map<string, number>();
  for (const column of cols) {
    seenLabels.set(column.label, (seenLabels.get(column.label) ?? 0) + 1);
  }
  const headerFor = (column: Concept) =>
    (seenLabels.get(column.label) ?? 0) > 1
      ? `${column.label} (${column.node_type.replace("_level", "").replace("_", " ")})`
      : column.label;

  const max = dishes.reduce(
    (m, d) => Math.max(m, ...d.cells.map((c) => c.diners)),
    0,
  );

  return (
    <div className="overflow-x-auto rounded-xl border border-black/10 bg-white dark:border-white/10 dark:bg-neutral-900">
      <table className="w-full border-collapse text-sm">
        <caption className="sr-only">
          Each dish and the concepts it carries, shaded by how many of your
          diners want each concept.
        </caption>
        <thead>
          <tr>
            <th scope="col" className="p-3 text-left font-medium text-neutral-500">
              Dish
            </th>
            {cols.map((column) => (
              <th
                key={column.key}
                scope="col"
                className="p-2 text-center text-xs font-medium text-neutral-500"
              >
                {headerFor(column)}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {dishes.map((dish) => {
            const byKey = new Map(dish.cells.map((c) => [c.concept.key, c]));
            return (
              <tr key={dish.menu_item_id} className="border-t border-black/5 dark:border-white/5">
                <th scope="row" className="p-3 text-left font-medium">
                  {dish.name}
                </th>
                {cols.map((column) => {
                  const key = column.key;
                  const cell = byKey.get(key);
                  const diners = cell?.diners ?? 0;
                  const carried = cell !== undefined;
                  return (
                    <td key={key} className="p-1 text-center">
                      <div
                        // A 2px gap between fills, so adjacent cells read as
                        // separate marks rather than one continuous field.
                        className="mx-auto flex h-9 w-full min-w-11 items-center justify-center rounded-md text-xs tabular-nums"
                        style={{
                          background: carried ? rampStep(diners, max) : undefined,
                          // Ink stays on text tokens; the fill carries the
                          // magnitude. Dark text on the pale end, light on the
                          // deep end.
                          color:
                            diners > max * 0.6 ? "#ffffff" : undefined,
                        }}
                        title={
                          carried
                            ? `${dish.name} carries ${byKey.get(key)!.concept.label} · ${diners} diners want it`
                            : `${dish.name} does not carry this`
                        }
                      >
                        {carried ? (diners > 0 ? diners : "·") : ""}
                      </div>
                    </td>
                  );
                })}
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}
