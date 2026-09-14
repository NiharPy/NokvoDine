"use client";

import { useState } from "react";
import Image from "next/image";
import { coverHue, type MarketCard } from "@/lib/dine/market";

/** Real kitchen photography, with a typographic fallback if absent or broken. */
export function Cover({ card, featured = false }: { card: Pick<MarketCard, "slug" | "name" | "cuisine" | "cover_image_url">; featured?: boolean }) {
  const [failed, setFailed] = useState(false);
  if (card.cover_image_url && !failed) {
    return (
      <div className="dine-kitchen-cover">
        <Image src={card.cover_image_url} alt="" fill
          sizes={featured ? "(max-width: 760px) 92vw, (max-width: 1200px) 44vw, 520px" : "(max-width: 639px) 92vw, (max-width: 1023px) 44vw, 380px"}
          loading={featured ? "eager" : "lazy"}
          className="object-cover" onError={() => setFailed(true)} />
      </div>
    );
  }
  return (
    <div aria-hidden="true" className="dine-kitchen-cover dine-cover-letterpress" style={{ ["--cover-hue" as string]: String(coverHue(card.slug)) }}>
      <span className="dine-cover-caption">THE HYDERABAD KITCHENS</span>
      <span className="dine-cover-letter dine-display">{card.name.trim().charAt(0).toUpperCase()}</span>
      <span className="dine-cover-rule" />
      <span className="dine-cover-cuisine">{card.cuisine || "Made with good taste"}</span>
    </div>
  );
}
