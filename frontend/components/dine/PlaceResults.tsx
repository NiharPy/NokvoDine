"use client";

import { useEffect, useRef, useState } from "react";

import { MapPinIcon } from "@/components/dine/Icons";
import { PlaceCard } from "@/components/dine/PlaceCard";
import { fetchPlaces, type Coords, type Place, type PlacesData } from "@/lib/dine/places";

/**
 * The kitchens found for one answer.
 *
 * Rendered UNDER the prose and DURING streaming, which is the opposite of how
 * `ReplyOptions` behaves — and deliberately. Options are held back until the
 * answer finishes because tapping one sends a message, and a half-formed
 * question must not be answerable. A card resolves nothing: reading it early
 * is the entire benefit, since it arrives seconds before the first token.
 */
export function PlaceResults({
  data,
  coords,
  onGrant,
  onAsk,
}: {
  data: PlacesData;
  /** Coordinates already granted this session, if any. */
  coords?: Coords;
  onGrant: (coords: Coords) => void;
  onAsk: (text: string) => void;
}) {
  const [places, setPlaces] = useState<Place[] | null>(null);
  const [locating, setLocating] = useState(false);
  const [refused, setRefused] = useState(false);
  const abort = useRef<AbortController | undefined>(undefined);

  useEffect(() => () => abort.current?.abort(), []);

  const shown = places ?? data.places ?? [];
  if (shown.length === 0) return null;

  const hasDistances = shown.some((p) => p.distance_km !== null);
  // Hidden once distances are on screen, once the diner has said no, and on
  // any browser without the API. Nothing here is worth a permission prompt the
  // diner did not ask for, so this is never triggered on load.
  const offerDistances =
    !hasDistances &&
    !refused &&
    typeof navigator !== "undefined" &&
    "geolocation" in navigator;

  function reload(next: Coords) {
    abort.current?.abort();
    const controller = new AbortController();
    abort.current = controller;
    void fetchPlaces(
      data.query ?? "",
      data.filters,
      next,
      controller.signal,
    ).then((found) => {
      setLocating(false);
      // Null means the re-run failed, and the cards already on screen are
      // kept. Replacing four real kitchens with nothing because a distance
      // lookup timed out would be a strictly worse screen than no distances.
      if (found?.length) setPlaces(found);
    });
  }

  function locate() {
    if (coords) {
      setLocating(true);
      reload(coords);
      return;
    }
    setLocating(true);
    navigator.geolocation.getCurrentPosition(
      (position) => {
        const next = {
          lat: position.coords.latitude,
          lng: position.coords.longitude,
        };
        // Lifted so every LATER turn is searched with coordinates server-side
        // and never has to ask again.
        onGrant(next);
        reload(next);
      },
      () => {
        // A refusal is an answer, not an error. The control disappears and
        // the cards carry on being useful without it.
        setLocating(false);
        setRefused(true);
      },
      { timeout: 8000, maximumAge: 300_000 },
    );
  }

  return (
    <section className="mt-3.5" aria-label="Restaurants found">
      <div className="mb-2 flex items-center justify-between gap-3">
        <h2 className="text-[10.5px] font-semibold tracking-[0.09em] text-dine-ink-3 uppercase">
          {shown.length} {shown.length === 1 ? "kitchen" : "kitchens"}
          {data.query ? ` for “${data.query}”` : ""}
        </h2>
        {offerDistances && (
          <button
            type="button"
            onClick={locate}
            disabled={locating}
            className="dine-focus inline-flex shrink-0 items-center gap-1 rounded-dine-pill px-2 py-1 text-[11.5px] font-medium text-dine-ink-3 transition-colors hover:bg-dine-surface-2 hover:text-dine-ink-2 disabled:opacity-60"
          >
            <MapPinIcon className="size-3.5" />
            {locating ? "Locating…" : "Show distances"}
          </button>
        )}
      </div>

      <div className="flex flex-col gap-2.5">
        {shown.map((place, i) => (
          <div
            key={place.slug}
            className="dine-rise"
            // Staggered on the FAST duration, not the slow one: four cards at
            // 420ms each would still be arriving after the diner has started
            // reading the first.
            style={{ animationDelay: `${i * 55}ms` }}
          >
            <PlaceCard place={place} data={data} onAsk={onAsk} />
          </div>
        ))}
      </div>
    </section>
  );
}
