"use client";

/**
 * Client for `GET /api/discovery/market` — the marketplace behind `/dine`.
 *
 * `places.ts` fetches the kitchens that matched a craving. This fetches the
 * page a diner sees when they have not asked for anything at all, which until
 * now was a blank prompt and four suggestion chips.
 *
 * Public and unauthenticated, like every other client in this folder, and it
 * sends no credentials for the reason `places.ts` states: attaching a session
 * cookie to a request that ignores it only widens what a CORS mistake could
 * expose.
 */

import { whatsappHandoff } from "@/lib/dine/search";

const API = process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000";

export type MarketCard = {
  slug: string;
  name: string;
  cuisine: string | null;
  locality: string | null;
  distance_km: number | null;
  whatsapp_phone: string | null;
  is_demo: boolean;

  /**
   * NULL, not false, when the kitchen has never configured hours — and the UI
   * must keep that distinction. "We don't know" and "it is shut" are different
   * sentences, and only one of them should stop a diner messaging them.
   */
  open_now: boolean | null;
  opens_at: string | null;
  hours: string | null;

  /** The kitchen's own photo, else its first dish photo, else null. */
  cover_image_url: string | null;
  from_paise: number | null;
  veg_only: boolean;
  is_new: boolean;
};

export type MarketRail = {
  key: string;
  title: string;
  /**
   * What put these kitchens here and in what order. Shipped BY THE SERVER with
   * every rail rather than written into this file, so the explanation a diner
   * reads cannot drift away from the code that actually did the ranking.
   */
  why: string;
  /**
   * ⚠️ False on every browse band, and the UI must respect it. The radius rule
   * binds what this product CALLS A PICK; a band labelled "a bit further" is
   * browsing, and presenting it as a recommendation would break the promise
   * the server went to some trouble to keep.
   */
  is_recommendation: boolean;
  cards: MarketCard[];
};

export type Market = {
  rails: MarketRail[];
  radius_km: number;
  browse_km: number;
  window: string;
  located: boolean;
};

export type Coords = { lat: number; lng: number };

const SEED_KEY = "nokvo.dine.seed";

/**
 * The rotation seed for this visit.
 *
 * ⚠️ NOT AN IDENTITY, AND DELIBERATELY NOT DURABLE. `sessionStorage`, so it
 * dies with the tab; nothing is stored against it server-side and nothing about
 * the diner is inferred from it. Its only job is to order kitchens that are
 * genuinely tied, differently for different people, so the top slot is shared
 * out instead of always going to whoever is first alphabetically.
 *
 * Stable within a visit because the alternative — a fresh seed per request —
 * would reshuffle cards under a thumb mid-scroll.
 *
 * ⚠️ A SEED FROM THE URL IS IGNORED. It is generated here and never read from
 * `location.search`, so a shared link cannot pin an order — and a restaurant
 * that works out which seed favours it has nothing to share. The server-side
 * rule is stronger still: a seed only reorders within a tier and can never move
 * a kitchen across a distance band.
 */
export function visitSeed(): string {
  if (typeof window === "undefined") return "";
  try {
    const existing = window.sessionStorage.getItem(SEED_KEY);
    if (existing) return existing;
    const fresh = crypto.randomUUID();
    window.sessionStorage.setItem(SEED_KEY, fresh);
    return fresh;
  } catch {
    // Private mode, or storage blocked entirely. A per-request seed still
    // rotates fairly across visitors; it just cannot promise a stable order
    // within one visit, which is a smaller loss than no page.
    return Math.random().toString(36).slice(2);
  }
}

export async function fetchMarket(
  coords: Coords | undefined,
  signal?: AbortSignal,
): Promise<Market> {
  const params = new URLSearchParams({ seed: visitSeed() });
  if (coords) {
    params.set("lat", String(coords.lat));
    params.set("lng", String(coords.lng));
  }

  const response = await fetch(`${API}/api/discovery/market?${params}`, {
    signal,
    headers: { Accept: "application/json" },
  });
  if (!response.ok) throw new Error(`market ${response.status}`);
  return (await response.json()) as Market;
}

/** The message a diner arrives in the kitchen's WhatsApp with, already typed. */
export function marketHandoff(card: MarketCard): string | null {
  if (!card.whatsapp_phone) return null;
  return whatsappHandoff(
    card.whatsapp_phone,
    `Hi ${card.name}, I found you on NOKVO Dine. Could I see the menu?`,
  );
}

/** "1.2 km" / "600 m". Null distance renders nothing rather than "0 km". */
export function describeDistance(km: number | null): string | null {
  if (km === null) return null;
  return km < 1 ? `${Math.round(km * 1000)} m` : `${km} km`;
}

/**
 * A deterministic hue for a kitchen with no photograph.
 *
 * ⚠️ SO THAT "NO IMAGE" IS A DESIGN RATHER THAN A HOLE. Twelve photo-less
 * kitchens rendered identically read as a broken directory; the same twelve in
 * twelve different colours read as a set. Derived from the slug, so a kitchen's
 * colour is its own and does not change between visits or between viewers.
 */
export function coverHue(slug: string): number {
  let hash = 0;
  for (let i = 0; i < slug.length; i += 1) {
    hash = (hash * 31 + slug.charCodeAt(i)) % 360;
  }
  return hash;
}
