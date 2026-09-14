"use client";

import Link from "next/link";
import { Cover } from "@/components/dine/market/Cover";
import { DemoBadge, VegMark } from "@/components/dine/Marks";
import { describeDistance, type MarketCard as Card } from "@/lib/dine/market";
import { formatPaise } from "@/lib/money";
import { useMobileReveal } from "@/lib/dine/motion";

export function MarketCard({ card, featured = false, index = 0 }: { card: Card; featured?: boolean; index?: number }) {
  const reveal = useMobileReveal<HTMLAnchorElement>((index % 3) * 45);
  const distance = describeDistance(card.distance_km);
  const closed = card.open_now === false;
  const body = (
    <>
      <div className="dine-kitchen-image">
        <Cover key={card.cover_image_url} card={card} featured={featured} />
        <div className="dine-kitchen-badges">
          {closed ? <span className="dine-kitchen-status">{card.opens_at ? `Opens ${card.opens_at}` : "Closed now"}</span>
            : card.open_now === true ? <span className="dine-kitchen-status"><span className="dine-status-dot" />Open now</span> : null}
          {card.is_demo ? <DemoBadge /> : card.is_new ? <span className="dine-kitchen-status">New arrival</span> : null}
        </div>
      </div>
      <div className="dine-kitchen-body">
        <div className="dine-kitchen-heading"><h3 className="dine-display">{card.name}</h3>{card.veg_only && <VegMark veg />}</div>
        <p className="dine-kitchen-description">{[card.cuisine, card.locality].filter(Boolean).join(" · ") || "A Hyderabad kitchen"}</p>
        <div className="dine-kitchen-details">
          {distance && <span>{distance} away</span>}
          {card.from_paise !== null && <span>From <strong>{formatPaise(card.from_paise)}</strong></span>}
          {!distance && card.from_paise === null && <span>Explore the kitchen&rsquo;s menu</span>}
        </div>
        <div className="dine-kitchen-action">
          <span>Explore menu &amp; kitchen</span><span className="ml-auto" aria-hidden="true">↗</span>
        </div>
      </div>
    </>
  );
  const className = `dine-kitchen-card dine-focus ${featured ? "dine-kitchen-featured" : ""}`;
  return <Link ref={reveal} href={`/dine/${encodeURIComponent(card.slug)}`} className={className}>{body}</Link>;
}
