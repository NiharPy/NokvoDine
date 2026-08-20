"use client";

import { formatPaise } from "@/lib/money";
import type { DishHit, RestaurantHit, SearchResults } from "@/lib/dine/search";

/**
 * The type-ahead panel above the composer.
 *
 * Opens UPWARD. The composer is pinned to the bottom of the panel, so a
 * dropdown would render off-screen; on a phone with the keyboard up there is
 * nothing below the field at all.
 *
 * Two groups, one flat keyboard sequence. The diner presses ↓ four times and
 * crosses from restaurants into dishes without knowing there was a boundary,
 * which is why `flatten()` exists rather than each group tracking its own
 * index.
 */

export type Row =
  | { kind: "restaurant"; hit: RestaurantHit }
  | { kind: "dish"; hit: DishHit };

/** One keyboard sequence over both groups, restaurants first. */
export function flatten(results: SearchResults): Row[] {
  return [
    ...results.restaurants.map((hit) => ({ kind: "restaurant" as const, hit })),
    ...results.dishes.map((hit) => ({ kind: "dish" as const, hit })),
  ];
}

export function SearchPanel({
  results,
  rows,
  active,
  onHover,
  onPick,
}: {
  results: SearchResults;
  rows: Row[];
  active: number;
  onHover: (index: number) => void;
  onPick: (row: Row) => void;
}) {
  if (rows.length === 0) return null;

  const dishOffset = results.restaurants.length;

  return (
    // The hint bar sits OUTSIDE the scrolling list. As a sticky child of the
    // scroller it covered whatever row happened to be under it mid-scroll,
    // which on a five-row list is most of the time.
    // NO entrance animation, deliberately. Everything else on this surface
    // rises in over 420ms; a result list must not. It reopens on nearly every
    // keystroke, so an animation means it spends its life fading rather than
    // being read — and the compositor layer a running animation forces made
    // the panel blend with the thread behind it. Instant is also the correct
    // feeling: these results were already fetched.
    <div
      className="absolute inset-x-0 bottom-full z-20 mb-2 overflow-hidden rounded-dine-card border border-dine-line bg-dine-panel shadow-[var(--dine-shadow-panel)]"
    >
    <div
      id="dine-search-results"
      role="listbox"
      aria-label="Search results"
      className="dine-scroll max-h-[min(20rem,44vh)] overflow-y-auto overscroll-contain"
    >
      {results.restaurants.length > 0 && (
        <>
          <GroupLabel>Restaurants</GroupLabel>
          {results.restaurants.map((hit, i) => (
            <RowButton
              key={hit.slug}
              index={i}
              active={active === i}
              onHover={onHover}
              onPick={() => onPick({ kind: "restaurant", hit })}
            >
              <div className="min-w-0 flex-1">
                <p className="truncate text-[14px] font-medium text-dine-ink">
                  {hit.name}
                  {hit.is_demo && <DemoBadge />}
                </p>
                <p className="mt-0.5 truncate text-[12px] text-dine-ink-3">
                  {[hit.cuisine, hit.area].filter(Boolean).join(" · ") ||
                    "Restaurant"}
                </p>
              </div>
              {/* Absent whenever either side lacks coordinates — the backend
                  returns null rather than a guess, and so does this. */}
              {hit.distance_km !== null && (
                <span className="shrink-0 self-center text-[12px] tabular-nums text-dine-ink-2">
                  {hit.distance_km} km
                </span>
              )}
            </RowButton>
          ))}
        </>
      )}

      {results.dishes.length > 0 && (
        <>
          <GroupLabel>Dishes</GroupLabel>
          {results.dishes.map((hit, i) => (
            <RowButton
              key={hit.id}
              index={dishOffset + i}
              active={active === dishOffset + i}
              onHover={onHover}
              onPick={() => onPick({ kind: "dish", hit })}
            >
              <VegMark veg={hit.veg} />
              <div className="min-w-0 flex-1">
                <p className="truncate text-[14px] font-medium text-dine-ink">
                  {hit.name}
                </p>
                <p className="mt-0.5 truncate text-[12px] text-dine-ink-3">
                  {hit.restaurant_name}
                  {hit.is_demo && <DemoBadge />}
                </p>
              </div>
              <span className="shrink-0 self-center text-[13px] font-medium tabular-nums text-dine-ink-2">
                {formatPaise(hit.price_paise)}
              </span>
            </RowButton>
          ))}
        </>
      )}

      </div>

      <p className="hidden border-t border-dine-line/60 px-3.5 py-2 text-[11px] text-dine-ink-3 sm:block">
        <Key>↑</Key> <Key>↓</Key> to move · <Key>↵</Key> to open on WhatsApp ·{" "}
        <Key>esc</Key> to dismiss
      </p>
    </div>
  );
}

function GroupLabel({ children }: { children: React.ReactNode }) {
  return (
    <p className="px-3.5 pt-3 pb-1.5 text-[10.5px] font-semibold tracking-[0.09em] text-dine-ink-3 uppercase">
      {children}
    </p>
  );
}

function RowButton({
  index,
  active,
  onHover,
  onPick,
  children,
}: {
  index: number;
  active: boolean;
  onHover: (index: number) => void;
  onPick: () => void;
  children: React.ReactNode;
}) {
  return (
    <button
      type="button"
      role="option"
      aria-selected={active}
      onMouseEnter={() => onHover(index)}
      // The composer must keep focus through the click, or the panel unmounts
      // on blur before the click ever lands.
      onMouseDown={(event) => event.preventDefault()}
      onClick={onPick}
      className={`flex w-full items-start gap-2.5 px-3.5 py-2.5 text-left transition-colors ${
        active ? "bg-dine-surface-2" : "bg-transparent"
      }`}
    >
      {children}
    </button>
  );
}

/**
 * The Indian veg / non-veg mark.
 *
 * `--dine-veg` and `--dine-nonveg` were defined as semantic tokens rather than
 * decorative ones precisely for this: the square-and-dot is the first thing a
 * diner looks at on a menu, and for a great many of them it decides whether
 * the rest of the row is worth reading.
 */
function VegMark({ veg }: { veg: boolean }) {
  const tone = veg ? "text-dine-veg" : "text-dine-nonveg";
  return (
    <span
      className={`mt-[3px] grid size-3.5 shrink-0 place-items-center rounded-[3px] border-[1.5px] border-current ${tone}`}
      aria-label={veg ? "Vegetarian" : "Non-vegetarian"}
      title={veg ? "Vegetarian" : "Non-vegetarian"}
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
function DemoBadge() {
  return (
    <span className="ml-1.5 rounded-dine-pill border border-dine-line px-1.5 py-px align-middle text-[9.5px] font-semibold tracking-wide text-dine-ink-3 uppercase">
      Demo
    </span>
  );
}

function Key({ children }: { children: React.ReactNode }) {
  return (
    <kbd className="rounded-[4px] border border-dine-line px-1 font-sans text-[10px] text-dine-ink-2">
      {children}
    </kbd>
  );
}
