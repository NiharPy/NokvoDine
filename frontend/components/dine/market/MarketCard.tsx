"use client";

import { Cover } from "@/components/dine/market/Cover";
import { DemoBadge, VegMark } from "@/components/dine/Marks";
import { ExternalLinkIcon, WhatsAppGlyph } from "@/components/dine/Icons";
import {
  describeDistance,
  marketHandoff,
  type MarketCard as Card,
} from "@/lib/dine/market";
import { formatPaise } from "@/lib/money";

/**
 * One kitchen, as something to browse.
 *
 * ⚠️ SEPARATE FROM `PlaceCard`, AND NOT A DUPLICATE OF IT. That card answers
 * "here is what matched your craving" and leads with the dishes that matched —
 * it only makes sense underneath a question. This one answers "here is a
 * kitchen near you" and leads with identity, distance and what it costs to eat
 * there, because nobody has asked anything yet. Merging them would mean one
 * component with a mode flag and two half-right layouts.
 *
 * Ends in the same single action for the same reason (README §29, §31): this
 * surface takes no orders, so the only thing it can do is put the diner in
 * front of the kitchen's own WhatsApp, with the message typed and unsent.
 */
export function MarketCard({ card }: { card: Card }) {
  const href = marketHandoff(card);
  const distance = describeDistance(card.distance_km);
  const closed = card.open_now === false;

  const body = (
    <>
      <div className="relative">
        <Cover card={card} />

        {/* ⚠️ CLOSED IS STATED, NOT IMPLIED BY DIMMING. A card at 60% opacity
            reads as a loading state; a word reads as a fact. And `open_now`
            being null means the kitchen never set hours — "we don't know" is
            not "it is shut", so nothing is printed for it at all. */}
        {closed && (
          <span className="absolute left-2.5 top-2.5 rounded-dine-pill bg-dine-ink/85 px-2 py-[3px] text-[10.5px] font-semibold tracking-wide text-dine-panel uppercase backdrop-blur-sm">
            {card.opens_at ? `Opens ${card.opens_at}` : "Closed"}
          </span>
        )}
        {card.is_new && !closed && (
          <span className="absolute left-2.5 top-2.5 rounded-dine-pill bg-dine-brand px-2 py-[3px] text-[10.5px] font-semibold tracking-wide text-dine-brand-ink uppercase">
            New
          </span>
        )}
        {card.is_demo && <DemoBadge className="absolute right-2.5 top-2.5" />}
      </div>

      <div className="flex min-w-0 flex-1 flex-col gap-1.5 p-3.5">
        <div className="flex items-start gap-2">
          <h3 className="min-w-0 flex-1 truncate text-[15px] font-semibold leading-snug text-dine-ink">
            {card.name}
          </h3>
          {card.veg_only && <VegMark veg className="mt-0.5" />}
        </div>

        <p className="truncate text-[12.5px] leading-none text-dine-ink-3">
          {[card.cuisine, card.locality].filter(Boolean).join(" · ") || " "}
        </p>

        <div className="mt-auto flex items-center gap-2 pt-2 text-[12.5px] text-dine-ink-2">
          {distance && (
            <span className="font-medium tabular-nums text-dine-ink">
              {distance}
            </span>
          )}
          {card.from_paise !== null && (
            <>
              {distance && <span className="text-dine-ink-3">·</span>}
              <span className="tabular-nums">
                from {formatPaise(card.from_paise)}
              </span>
            </>
          )}
          {href && (
            <WhatsAppGlyph className="ml-auto size-4 shrink-0 text-dine-veg" />
          )}
          {!href && <ExternalLinkIcon className="ml-auto size-3.5 text-dine-ink-3" />}
        </div>
      </div>
    </>
  );

  const shell =
    "dine-focus group flex w-[15.5rem] shrink-0 snap-start flex-col overflow-hidden rounded-dine-card border border-dine-line bg-dine-surface text-left transition-all duration-200 hover:-translate-y-0.5 hover:border-dine-brand/60 hover:shadow-[var(--dine-shadow-card)]";

  // ⚠️ NOTHING IS SENT FROM A TAP. `wa.me` opens the conversation with the
  // message already typed and the diner presses send themselves — the rule
  // `PlaceCard` states and this must not quietly break.
  if (!href) {
    return <div className={shell}>{body}</div>;
  }
  return (
    <a href={href} target="_blank" rel="noopener noreferrer" className={shell}>
      {body}
    </a>
  );
}
