"use client";

import Image from "next/image";

import { coverHue, type MarketCard } from "@/lib/dine/market";

/**
 * The picture at the top of a market card, in three tiers.
 *
 *   1. the kitchen's own cover photo          `restaurants.cover_image_url`
 *   2. the first dish photo it has            resolved server-side
 *   3. a typographic cover, drawn here        always available
 *
 * ⚠️ TIER THREE IS THE POINT, not a placeholder. Today NO fixture carries a
 * photograph and a real restaurant may never upload one — so "no image" is the
 * common case, and a card that only looks finished with a photo is a card that
 * mostly looks broken. The initial is set in the display serif over a hue
 * derived from the slug, so twelve photo-less kitchens render as twelve
 * different things rather than twelve grey boxes.
 *
 * The colours live in `.dine-cover` (globals.css) rather than inline, because
 * an inline `oklch()` cannot answer `prefers-color-scheme` and a cover that
 * only works in light mode is the classic unreadable-in-dark bug.
 */
export function Cover({ card }: { card: MarketCard }) {
  if (card.cover_image_url) {
    return (
      <div className="relative aspect-[16/10] w-full overflow-hidden bg-dine-surface-2">
        <Image
          src={card.cover_image_url}
          alt=""
          fill
          sizes="(max-width: 640px) 70vw, 280px"
          className="object-cover transition-transform duration-500 group-hover:scale-[1.03]"
        />
      </div>
    );
  }

  return (
    <div
      aria-hidden="true"
      className="dine-cover relative flex aspect-[16/10] w-full items-center justify-center overflow-hidden"
      style={{ ["--cover-hue" as string]: String(coverHue(card.slug)) }}
    >
      <span className="dine-cover-initial dine-display select-none text-[52px] leading-none">
        {card.name.trim().charAt(0).toUpperCase()}
      </span>
    </div>
  );
}
