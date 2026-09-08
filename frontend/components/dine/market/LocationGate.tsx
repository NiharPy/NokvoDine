"use client";

import { useState } from "react";

import { BrandMark } from "@/components/dine/BrandMark";
import type { Coords } from "@/lib/dine/market";

/**
 * The screen before the marketplace knows where the diner is.
 *
 * ⚠️ THREE STATES, NOT TWO, AND THE THIRD IS THE ONE THAT MATTERS. A browser
 * that has BLOCKED the permission cannot be prompted again from script:
 * `getCurrentPosition` fails instantly and silently forever. A gate that only
 * knows "asked" and "granted" therefore renders a button that does nothing at
 * all for anybody who tapped Block once, which is the worst possible version
 * of this screen. So a denial is caught, named, and answered with the only
 * thing that actually works — telling them where the switch is.
 *
 * ⚠️ AND A REFUSAL IS NOT A DEAD END. Declining still gets a page: a city-wide
 * browse, which the server marks as not-a-recommendation because a
 * recommendation it cannot place inside the radius is not one it may make.
 * Roughly a third of arrivals will decline, and a blank screen for them is a
 * worse answer than an honest list.
 */

type Props = {
  radiusKm: number;
  onLocated: (coords: Coords) => void;
  onDeclined: () => void;
};

export function LocationGate({ radiusKm, onLocated, onDeclined }: Props) {
  const [state, setState] = useState<"asking" | "locating" | "blocked">(
    "asking",
  );

  function locate() {
    if (typeof navigator === "undefined" || !("geolocation" in navigator)) {
      setState("blocked");
      return;
    }
    setState("locating");
    navigator.geolocation.getCurrentPosition(
      (position) =>
        onLocated({
          lat: position.coords.latitude,
          lng: position.coords.longitude,
        }),
      (error) => {
        // PERMISSION_DENIED (1) is the state a button cannot recover from;
        // a timeout or an unavailable sensor is worth another tap.
        setState(error.code === error.PERMISSION_DENIED ? "blocked" : "asking");
      },
      { timeout: 10_000, maximumAge: 300_000 },
    );
  }

  return (
    <div className="mx-auto flex w-full max-w-[34rem] flex-1 flex-col justify-center px-5 py-16">
      <div className="dine-rise">
        <BrandMark size={46} />
        {/* ⚠️ AN `h2`, NOT AN `h1`. The page already has one, in the header
            above — this was the second, which left `/dine` with two competing
            top-level headings and no single statement of what the page is.
            The type is unchanged; only the element is. */}
        <h2 className="dine-display mt-5 text-[34px] leading-[1.1] text-dine-ink sm:text-[40px]">
          What&rsquo;s good
          <br />
          around you?
        </h2>
        <p className="mt-3.5 text-[15px] leading-relaxed text-dine-ink-2">
          NOKVO only recommends kitchens within {radiusKm} km of where you are,
          so it needs to know roughly where that is.
        </p>
        <p className="mt-2 text-[13px] leading-relaxed text-dine-ink-3">
          Your location is used to work out distances and is never stored.
        </p>
      </div>

      {state === "blocked" ? (
        <div className="dine-rise mt-7 rounded-dine-card border border-dine-line bg-dine-surface p-4">
          <p className="text-[14px] leading-relaxed text-dine-ink">
            Location is switched off for this site.
          </p>
          <p className="mt-1.5 text-[13px] leading-relaxed text-dine-ink-2">
            {/* The only honest instruction: the browser will not ask again,
                and no button here can make it. */}
            Your browser won&rsquo;t ask again from here — tap the padlock or
            location icon in the address bar and allow it, then reload.
          </p>
          <button
            type="button"
            onClick={onDeclined}
            className="dine-focus mt-3.5 w-full rounded-dine-pill border border-dine-line px-4 py-2.5 text-[14px] font-medium text-dine-ink-2 transition-colors hover:border-dine-ink-3 hover:text-dine-ink"
          >
            Browse the whole city instead
          </button>
        </div>
      ) : (
        <div className="dine-rise mt-7 flex flex-col gap-2.5">
          <button
            type="button"
            onClick={locate}
            disabled={state === "locating"}
            className="dine-focus rounded-dine-pill bg-dine-brand px-5 py-3 text-[15px] font-semibold text-dine-brand-ink shadow-[var(--dine-shadow-brand)] transition-opacity hover:opacity-90 disabled:opacity-60"
          >
            {state === "locating" ? "Finding you…" : "Use my location"}
          </button>
          <button
            type="button"
            onClick={onDeclined}
            className="dine-focus rounded-dine-pill px-5 py-2.5 text-[13.5px] text-dine-ink-3 transition-colors hover:text-dine-ink-2"
          >
            Not now — show me the city
          </button>
        </div>
      )}
    </div>
  );
}
