"use client";

import { MarketCard } from "@/components/dine/market/MarketCard";
import type { MarketRail } from "@/lib/dine/market";

/** Keep the server's rankings and recommendation disclosures intact. */
export function Rail({ rail, index = 0 }: { rail: MarketRail; index?: number }) {
  if (rail.cards.length === 0) return null;
  return (
    <section className="dine-collection">
      <div className="dine-collection-heading">
        <div className="dine-collection-title"><span className="dine-collection-number" aria-hidden="true">{String(index + 1).padStart(2, "0")}</span><h2 className="dine-display">{rail.title}</h2></div>
        {!rail.is_recommendation && <span className="dine-collection-label">Explore the city</span>}
      </div>
      <details className="dine-collection-disclosure">
        <summary className="dine-focus">{rail.is_recommendation ? "How these kitchens are chosen" : "About this selection"}</summary>
        <p>{rail.why}</p>
      </details>
      <div className="dine-kitchen-grid">
        {rail.cards.map((card, cardIndex) => <MarketCard key={card.slug} card={card} index={cardIndex} />)}
      </div>
    </section>
  );
}
