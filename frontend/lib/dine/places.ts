"use client";

/**
 * Client for `GET /api/discovery/places` — the restaurant cards.
 *
 * The cards normally arrive as a `data-places` part on the chat stream, so
 * this module is NOT the primary path. It exists for the two things the
 * stream cannot do after the fact:
 *
 *   1. re-run the exact same search once the diner has granted their
 *      location, so the cards can say how far away each kitchen is;
 *   2. expand one kitchen's full menu behind "+N more".
 *
 * Public and unauthenticated, like the type-ahead in `search.ts`, and for the
 * same reason it sends no credentials: attaching a session cookie to a request
 * that ignores it only widens what a CORS mistake could expose.
 */

import { whatsappHandoff } from "@/lib/dine/search";
import { formatPaise } from "@/lib/money";

const API = process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000";

export type PlaceDish = {
  id: number;
  name: string;
  description: string | null;
  price_paise: number;
  veg: boolean;
  spice: string | null;
  popular: boolean;
  /** Null on every seeded row today — a card must look finished without one. */
  image_url: string | null;
  tags: string[];
};

export type Place = {
  slug: string;
  name: string;
  cuisine: string | null;
  /** The full sentence: "Within 6 km of Tolichowki, Hyderabad". */
  area: string | null;
  /** The locality parsed out of it, which is what fits on a card. */
  locality: string | null;
  distance_km: number | null;
  /** E.164 digits, ready for `wa.me/<number>`. Null means no handoff exists. */
  whatsapp_phone: string | null;
  is_demo: boolean;

  hours: string | null;
  /** "HH:MM", so a closed kitchen can say when it opens rather than just "closed". */
  opens_at: string | null;
  prep_time_minutes: number;
  /**
   * NULL, not false, when the kitchen has never configured hours — and the UI
   * must keep that distinction. "We don't know" and "it is shut" are different
   * sentences, and only one of them should stop a diner messaging them.
   */
  open_now: boolean | null;
  accepts_orders: boolean;

  dishes: PlaceDish[];
  /** Every dish that matched, not just the ones carried above. */
  dish_count: number;
  matched_on: "dish" | "name" | "cuisine" | "area";
};

/** The filters the backend resolved out of the diner's sentence. */
export type PlaceFilters = {
  veg: boolean | null;
  max_price_paise: number | null;
  spice: string | null;
};

/** The shape `backend/app/chat/api.py` puts on its `data-places` event. */
export type PlacesData = {
  places?: Place[];
  query?: string;
  filters?: PlaceFilters;
  located?: boolean;
};

export type Coords = { lat: number; lng: number };

/**
 * Re-run the search the server already ran, with coordinates attached.
 *
 * `query` and `filters` come straight back off the `data-places` payload, and
 * that is the whole point of them riding along: a diner who taps "Show
 * distances" must get the SAME kitchens back with distances added, not a
 * different set because the client guessed at the query.
 */
export async function fetchPlaces(
  query: string,
  filters: PlaceFilters | undefined,
  coords: Coords,
  signal?: AbortSignal,
): Promise<Place[] | null> {
  const params = new URLSearchParams({
    q: query,
    lat: String(coords.lat),
    lng: String(coords.lng),
  });
  if (filters?.veg != null) params.set("veg", String(filters.veg));
  if (filters?.max_price_paise != null) {
    params.set("max_price_paise", String(filters.max_price_paise));
  }
  if (filters?.spice) params.set("spice", filters.spice);

  try {
    const response = await fetch(`${API}/api/discovery/places?${params}`, {
      signal,
    });
    if (!response.ok) return null;
    const data: { places?: Place[] } = await response.json();
    return data.places ?? null;
  } catch {
    // Null, not an empty list. The caller keeps the cards it is already
    // showing — replacing four real kitchens with "none found" because a
    // distance lookup failed would be a strictly worse screen.
    return null;
  }
}

/** One kitchen's full public menu — what "+N more" expands into. */
export async function fetchPlaceMenu(
  slug: string,
  signal?: AbortSignal,
): Promise<PlaceDish[] | null> {
  try {
    const response = await fetch(
      `${API}/api/discovery/places/${encodeURIComponent(slug)}`,
      { signal },
    );
    if (!response.ok) return null;
    const data: { dishes?: PlaceDish[] } = await response.json();
    return data.dishes ?? null;
  } catch {
    return null;
  }
}

/**
 * What the diner's first WhatsApp message to a kitchen says.
 *
 * Pre-filled, never sent: `wa.me` opens the conversation with the text in the
 * box and the diner presses send on a message they have read. Naming the dish
 * matters — a kitchen that receives "Hi!" has to start by asking what they
 * want, which is the work discovery just did.
 */
export function handoffText(place: Place, dish?: PlaceDish): string {
  return dish
    ? `Hi! I'd like to order the ${dish.name}. (Found you on NOKVO Dine.)`
    : `Hi! I found ${place.name} on NOKVO Dine.`;
}

/** The `wa.me` URL for a kitchen, or null when it has no number yet. */
export function handoffUrl(place: Place, dish?: PlaceDish): string | null {
  if (!place.whatsapp_phone) return null;
  return whatsappHandoff(place.whatsapp_phone, handoffText(place, dish));
}

/**
 * WHY THIS KITCHEN IS ON THE SCREEN, in one line.
 *
 * The cards were showing the right kitchens and the right dishes and never
 * saying that the dishes were the REASON for the kitchen. A diner reading a
 * restaurant with three dishes under it has to infer the connection back to
 * what they typed; stating it costs one line and removes the inference.
 *
 * Built from `matched_on` and the craving the backend actually resolved, so
 * the line is derived from the search rather than written about it. It cannot
 * claim a match that did not happen.
 */
export function describeReason(place: Place, data: PlacesData): string {
  const query = data.query?.trim();
  const constraints = describeFilters(data.filters);

  // No keyword at all — "vegetarian dinner for two" — so the constraints ARE
  // the reason, and there is nothing else honest to say.
  if (!query) return constraints.join(" · ") || "Worth a look";

  const quoted = `“${query}”`;
  const lead =
    place.matched_on === "dish"
      ? `Matches ${quoted}`
      : place.matched_on === "cuisine"
        ? `${place.cuisine ?? "This cuisine"} kitchen`
        : place.matched_on === "area"
          ? `Delivers around ${place.locality ?? "here"}`
          : `The kitchen you named`;

  return [lead, ...constraints].join(" · ");
}

function describeFilters(filters: PlaceFilters | undefined): string[] {
  if (!filters) return [];
  const out: string[] = [];
  if (filters.veg === true) out.push("Vegetarian");
  if (filters.veg === false) out.push("Non-veg");
  if (filters.spice === "hot") out.push("Spicy");
  if (filters.spice === "mild") out.push("Mild");
  if (filters.max_price_paise != null) {
    out.push(`Under ${formatPaise(filters.max_price_paise)}`);
  }
  return out;
}
