"use client";

import { useEffect, useRef, useState } from "react";
import { MapPinIcon, ChevronRightIcon } from "@/components/dine/Icons";
import type { Coords } from "@/lib/dine/market";

type Props = {
  radiusKm: number;
  onLocated: (coords: Coords) => void;
  onDeclined: () => void;
};
type LocationState = "asking" | "locating" | "blocked" | "unavailable" | "timeout";

/** No discovery content or requests are mounted until this choice is made. */
export function LocationGate({ radiusKm, onLocated, onDeclined }: Props) {
  const [state, setState] = useState<LocationState>("asking");
  const active = useRef(true);
  useEffect(() => {
    active.current = true;
    return () => { active.current = false; };
  }, []);

  function locate() {
    if (!("geolocation" in navigator)) {
      setState("unavailable");
      return;
    }
    setState("locating");
    navigator.geolocation.getCurrentPosition(
      (position) => {
        if (active.current) {
          onLocated({ lat: position.coords.latitude, lng: position.coords.longitude });
        }
      },
      (error) => {
        if (!active.current) return;
        setState(error.code === 1 ? "blocked" : error.code === 3 ? "timeout" : "unavailable");
      },
      { timeout: 10_000, maximumAge: 300_000 },
    );
  }

  return (
    <section className="dine-location dine-rise" aria-labelledby="location-heading">
      <div className="dine-location-art" aria-hidden="true">
        <span className="dine-location-orbit" />
        <span className="dine-location-orbit" />
        <span className="dine-location-orbit" />
        <span className="dine-location-pin"><MapPinIcon className="size-7" /></span>
        <span className="dine-location-dot" />
      </div>
      <p className="dine-eyebrow">Good food starts close to home</p>
      <h1 id="location-heading" className="dine-display dine-location-title">
        A little closer.<br /><em>A little more delicious.</em>
      </h1>
      <p className="dine-location-copy">
        Tell us where you are. We&rsquo;ll find the kitchens<br className="hidden sm:block" />
        {" "}within {radiusKm} km worth getting to know.
      </p>
      <div className="dine-location-actions">
        {state === "blocked" ? (
          <div className="dine-location-feedback" role="status">
            <p>Location access is switched off.</p>
            <span>Allow location in your browser&rsquo;s site settings, then try again. You can also browse Hyderabad below.</span>
          </div>
        ) : state === "timeout" || state === "unavailable" ? (
          <div className="dine-location-feedback" role="status">
            <p>{state === "timeout" ? "Finding your location took a little too long." : "We couldn’t find your location."}</p>
            <span>Try again, or choose to browse Hyderabad below.</span>
          </div>
        ) : null}
        <button type="button" onClick={locate} disabled={state === "locating"} className="dine-primary dine-focus">
          <MapPinIcon className="size-[18px]" />
          <span aria-live="polite">{state === "locating" ? "Finding your neighbourhood…" : state === "asking" ? "Use my location" : "Try my location again"}</span>
          <ChevronRightIcon className="ml-auto size-4" />
        </button>
        <button type="button" onClick={onDeclined} className="dine-location-skip dine-focus">
          I&rsquo;ll browse Hyderabad instead <span aria-hidden="true">↗</span>
        </button>
      </div>
      <p className="dine-location-privacy">Just to find what&rsquo;s nearby. Your location is never stored.</p>
      <div className="dine-location-footer"><span>NOKVO DINE</span><span>Made for Hyderabad.</span></div>
    </section>
  );
}
