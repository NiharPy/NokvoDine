"use client";

import Link from "next/link";
import { createContext, useCallback, useContext, useState } from "react";
import { NokvoLockup } from "@/components/Logo";
import { ChevronDownIcon, MapPinIcon } from "@/components/dine/Icons";
import { ChatDock } from "@/components/dine/market/ChatDock";
import { LocationGate } from "@/components/dine/market/LocationGate";
import type { Coords } from "@/lib/dine/market";

const DineContext = createContext<{ coords?: Coords; ask: () => void } | null>(null);

export function useDine() {
  const context = useContext(DineContext);
  if (!context) throw new Error("Dine content must be inside DineShell");
  return context;
}

/** The layout keeps the location choice in memory across kitchen navigation. */
export function DineShell({ children }: { children: React.ReactNode }) {
  const [location, setLocation] = useState<{ coords?: Coords } | null>(null);
  const [assistantOpen, setAssistantOpen] = useState(false);
  const grantCoords = useCallback((coords: Coords) => setLocation({ coords }), []);
  const ask = useCallback(() => setAssistantOpen(true), []);

  return (
    <main className="dine-market">
      <header className="dine-header">
        <div className="dine-container dine-header-inner">
          <Link href="/dine" aria-label="NOKVO Dine home" className="dine-focus dine-wordmark">
            <NokvoLockup style={{ height: 22 }} />
          </Link>
          {location ? (
            <div className="dine-header-actions">
              <button type="button" className="dine-location-switch dine-focus" onClick={() => { setLocation(null); setAssistantOpen(false); }}>
                <MapPinIcon className="size-4" />
                <span>{location.coords ? "Near me" : "Hyderabad"}</span>
                <ChevronDownIcon className="size-3.5" />
                <span className="sr-only"> — change location</span>
              </button>
              <button type="button" className="dine-header-ask dine-focus" onClick={ask}>Ask NOKVO <span aria-hidden="true">↗</span></button>
            </div>
          ) : <span className="dine-header-city">Hyderabad, India</span>}
        </div>
      </header>
      {location === null ? (
        <LocationGate radiusKm={3} onLocated={grantCoords} onDeclined={() => setLocation({})} />
      ) : (
        <DineContext.Provider value={{ coords: location.coords, ask }}>
          {children}
          <ChatDock coords={location.coords} onGrantCoords={grantCoords} open={assistantOpen} onOpenChange={setAssistantOpen} />
        </DineContext.Provider>
      )}
    </main>
  );
}
