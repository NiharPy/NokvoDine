"use client";

import { useState } from "react";

import { MarketCard } from "@/components/dine/market/MarketCard";
import type { MarketRail } from "@/lib/dine/market";

/**
 * One row of the marketplace: a heading, the kitchens, and the reason.
 *
 * ⚠️ "WHY THESE?" IS A FEATURE, NOT A TOOLTIP. Every marketplace ranks, and
 * almost none of them will say how — which is what makes "we rank fairly" a
 * claim rather than a property. The sentence comes down from the server WITH
 * the rail, written by the code that did the ranking, so it cannot drift into
 * marketing. A restaurant that thinks it is being buried can read the rule that
 * buried it.
 *
 * ⚠️ A BROWSE BAND SAYS SO. `is_recommendation` is false for every band past
 * the radius, and this renders that as a visible note rather than treating all
 * rows alike — the distinction between "we recommend this" and "this also
 * exists" is the whole of the radius promise.
 */
export function Rail({ rail }: { rail: MarketRail }) {
  const [why, setWhy] = useState(false);

  if (rail.cards.length === 0) return null;

  return (
    <section className="min-w-0">
      <div className="mb-2.5 flex items-baseline gap-3 px-4 sm:px-6">
        <h2 className="dine-display text-[21px] leading-none text-dine-ink">
          {rail.title}
        </h2>
        <button
          type="button"
          onClick={() => setWhy((open) => !open)}
          aria-expanded={why}
          className="dine-focus rounded-dine-pill text-[12px] text-dine-ink-3 underline decoration-dotted underline-offset-4 transition-colors hover:text-dine-ink-2"
        >
          Why these?
        </button>
        {!rail.is_recommendation && (
          <span className="ml-auto hidden shrink-0 text-[11.5px] text-dine-ink-3 sm:inline">
            browsing, not a pick
          </span>
        )}
      </div>

      {why && (
        <p className="dine-rise mx-4 mb-3 max-w-[38rem] rounded-dine-card border border-dine-line bg-dine-surface/70 px-3.5 py-2.5 text-[13px] leading-relaxed text-dine-ink-2 sm:mx-6">
          {rail.why}
        </p>
      )}

      {/* Horizontal, snapping, and it scrolls inside itself — the page body
          must never scroll sideways. */}
      <div className="dine-scroll flex snap-x snap-mandatory gap-3 overflow-x-auto px-4 pb-2 sm:px-6">
        {rail.cards.map((card) => (
          <MarketCard key={card.slug} card={card} />
        ))}
        {/* A tail spacer, so the last card can rest clear of the edge rather
            than being clipped by the padding. */}
        <span className="w-1 shrink-0" aria-hidden="true" />
      </div>
    </section>
  );
}
