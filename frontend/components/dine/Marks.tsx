/**
 * The two marks that carry meaning rather than decoration.
 *
 * Lifted out of `SearchResults.tsx` when the discovery cards needed both. They
 * are shared rather than copied for a reason specific to each: the veg mark is
 * a legal-adjacent symbol that must look the same everywhere it appears, and
 * the demo badge is a promise the backend is relying on the client to keep.
 */

/**
 * The Indian veg / non-veg mark.
 *
 * `--dine-veg` and `--dine-nonveg` were defined as semantic tokens rather than
 * decorative ones precisely for this: the square-and-dot is the first thing a
 * diner looks at on a menu, and for a great many of them it decides whether
 * the rest of the row is worth reading.
 */
export function VegMark({ veg, className = "" }: { veg: boolean; className?: string }) {
  const tone = veg ? "text-dine-veg" : "text-dine-nonveg";
  const label = veg ? "Vegetarian" : "Non-vegetarian";
  return (
    <span
      className={`grid size-3.5 shrink-0 place-items-center rounded-[3px] border-[1.5px] border-current ${tone} ${className}`}
      aria-label={label}
      title={label}
    >
      <span className="size-1.5 rounded-full bg-current" />
    </span>
  );
}

/**
 * Seeded listings are marked, never silently mixed in.
 *
 * All twelve seeded restaurants are `is_demo` today, so the backend flags
 * rather than filters them — which only keeps the promise if the UI actually
 * prints the flag. A demo listing shown as a real business is a restaurant
 * that cannot fill the order.
 */
export function DemoBadge({ className = "" }: { className?: string }) {
  return (
    <span
      className={`rounded-dine-pill border border-dine-line px-1.5 py-px align-middle text-[9.5px] font-semibold tracking-wide text-dine-ink-3 uppercase ${className}`}
    >
      Demo
    </span>
  );
}
