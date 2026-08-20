"use client";

import { useEffect, useRef, useState } from "react";

/**
 * Client for `GET /api/discovery/search` — the type-ahead behind the chat box.
 *
 * The endpoint is public (README §29), so unlike `transport.ts` this sends no
 * credentials: attaching a session cookie to a request that ignores it only
 * widens what a CORS misconfiguration could expose.
 *
 * SEARCH IS AN ENHANCEMENT, NOT THE PRODUCT. Every failure here is swallowed
 * and renders as "no suggestions". A diner can always just ask the question —
 * that is the actual feature — and an error card hanging under the composer
 * because a search request timed out would make the surface look broken while
 * it is working perfectly.
 */

const API = process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000";

/** Matches `MIN_QUERY` in backend/app/api/discovery.py. */
const MIN_QUERY = 2;
/** Long enough that a fast typist makes one request, not eight. */
const DEBOUNCE_MS = 180;

export type RestaurantHit = {
  slug: string;
  name: string;
  cuisine: string | null;
  area: string | null;
  distance_km: number | null;
  whatsapp_phone: string | null;
  is_demo: boolean;
};

export type DishHit = {
  id: number;
  name: string;
  description: string | null;
  price_paise: number;
  veg: boolean;
  spice: string | null;
  restaurant_slug: string;
  restaurant_name: string;
  restaurant_whatsapp_phone: string | null;
  is_demo: boolean;
};

export type SearchResults = {
  query: string;
  restaurants: RestaurantHit[];
  dishes: DishHit[];
};

const EMPTY: SearchResults = { query: "", restaurants: [], dishes: [] };

/**
 * Debounced, abortable search over `query`.
 *
 * The AbortController is the load-bearing part. Without it, typing "biryani"
 * leaves seven requests in flight whose responses arrive in whatever order the
 * network decides, and the dropdown ends up showing results for "biry" because
 * that one happened to land last. Aborting on every change makes the newest
 * query the only one that can win.
 */
export function useDiscoverySearch(query: string): SearchResults {
  const [results, setResults] = useState<SearchResults>(EMPTY);
  const latest = useRef(0);
  const term = query.trim();

  useEffect(() => {
    if (term.length < MIN_QUERY) return;

    const controller = new AbortController();
    const generation = ++latest.current;

    const timer = setTimeout(() => {
      void fetch(
        `${API}/api/discovery/search?q=${encodeURIComponent(term)}`,
        { signal: controller.signal },
      )
        .then((response) => (response.ok ? response.json() : null))
        .then((data: SearchResults | null) => {
          // A response from a query the diner has already typed past is stale
          // even if it arrives first; the generation check drops it.
          if (data && generation === latest.current) setResults(data);
        })
        .catch(() => undefined);
    }, DEBOUNCE_MS);

    return () => {
      clearTimeout(timer);
      controller.abort();
    };
  }, [term]);

  // Emptiness is DERIVED, not stored. Clearing state from inside the effect
  // would mean a render showing the old results, then a second render clearing
  // them — a visible flash of the previous query's list every time the diner
  // deletes back below two characters. Returning EMPTY straight from render
  // means that state never exists.
  //
  // What is deliberately NOT derived away: while typing forwards, `results`
  // belongs to a prefix of the current term for about 180ms. That staleness is
  // wanted — blanking the list between keystrokes is worse than showing the
  // answer to one letter ago — and the generation check above is what stops a
  // genuinely out-of-order response from winning.
  return term.length < MIN_QUERY ? EMPTY : results;
}

/**
 * The handoff URL for a restaurant's own WhatsApp.
 *
 * This is what `Restaurant.whatsapp_phone` exists for: discovery finds the
 * kitchen, and the kitchen's own agent takes the order. `wa.me` opens the
 * conversation with the text pre-filled — it does NOT send it, so the diner
 * still presses send on a message they have read.
 */
export function whatsappHandoff(phone: string, text: string): string {
  return `https://wa.me/${phone}?text=${encodeURIComponent(text)}`;
}
