"use client";

import { useCallback, useEffect, useState } from "react";
import { NokvoLockup } from "@/components/Logo";
import { ChevronDownIcon, MapPinIcon } from "@/components/dine/Icons";
import { ChatDock } from "@/components/dine/market/ChatDock";
import { LocationGate } from "@/components/dine/market/LocationGate";
import { MarketCard } from "@/components/dine/market/MarketCard";
import { Rail } from "@/components/dine/market/Rail";
import { fetchMarket, type Coords, type Market } from "@/lib/dine/market";

/** A missing decision is different from an explicit city-wide browse. */
export default function MarketShell({ children }: { children?: React.ReactNode }) {
  const [location, setLocation] = useState<{ coords?: Coords } | null>(null);
  const [assistantOpen, setAssistantOpen] = useState(false);
  const grantCoords = useCallback((coords: Coords) => setLocation({ coords }), []);

  return (
    <main className="dine-market">
      <header className="dine-header">
        <div className="dine-container dine-header-inner">
          <a href="/dine" aria-label="NOKVO Dine home" className="dine-focus dine-wordmark">
            <NokvoLockup style={{ height: 22 }} />
          </a>
          {location ? (
            <div className="dine-header-actions">
              <button type="button" className="dine-location-switch dine-focus" onClick={() => { setLocation(null); setAssistantOpen(false); }}>
                <MapPinIcon className="size-4" />
                <span>{location.coords ? "Near me" : "Hyderabad"}</span>
                <ChevronDownIcon className="size-3.5" />
                <span className="sr-only"> — change location</span>
              </button>
              <button type="button" className="dine-header-ask dine-focus" onClick={() => setAssistantOpen(true)}>Ask NOKVO <span aria-hidden="true">↗</span></button>
            </div>
          ) : <span className="dine-header-city">Hyderabad, India</span>}
        </div>
      </header>
      {location === null ? (
        <LocationGate radiusKm={3} onLocated={grantCoords} onDeclined={() => setLocation({})} />
      ) : (
        <>
          <Marketplace key={location.coords ? `${location.coords.lat},${location.coords.lng}` : "city"} coords={location.coords} onAsk={() => setAssistantOpen(true)} />
          {children}
          <ChatDock coords={location.coords} onGrantCoords={grantCoords} open={assistantOpen} onOpenChange={setAssistantOpen} />
        </>
      )}
    </main>
  );
}

type Filter = "all" | "open" | "veg" | "new";
const FILTERS: { value: Filter; label: string }[] = [
  { value: "all", label: "All kitchens" },
  { value: "open", label: "Open now" },
  { value: "veg", label: "Pure veg" },
  { value: "new", label: "New arrivals" },
];

function Marketplace({ coords, onAsk }: { coords?: Coords; onAsk: () => void }) {
  const [market, setMarket] = useState<Market | null>(null);
  const [failed, setFailed] = useState(false);
  const [attempt, setAttempt] = useState(0);
  const [query, setQuery] = useState("");
  const [filter, setFilter] = useState<Filter>("all");

  useEffect(() => {
    const controller = new AbortController();
    fetchMarket(coords, controller.signal)
      .then((result) => { if (!controller.signal.aborted) setMarket(result); })
      .catch(() => { if (!controller.signal.aborted) setFailed(true); });
    return () => controller.abort();
  }, [coords, attempt]);

  const featuredRail = market?.rails.find((rail) => rail.cards.some((card) => !card.is_demo && card.open_now !== false && card.whatsapp_phone));
  const featured = featuredRail?.cards.find((card) => !card.is_demo && card.open_now !== false && card.whatsapp_phone);
  const normalized = query.trim().toLocaleLowerCase();
  const filtering = normalized !== "" || filter !== "all";
  const rails = (market?.rails ?? []).map((rail) => ({
    ...rail,
    cards: rail.cards.filter((card) => {
      const matches = [card.name, card.cuisine, card.locality].filter(Boolean).join(" ").toLocaleLowerCase().includes(normalized);
      return matches && (filter === "all" || (filter === "open" && card.open_now === true) || (filter === "veg" && card.veg_only) || (filter === "new" && card.is_new));
    }),
  })).filter((rail) => rail.cards.length > 0);

  return (
    <div className="dine-container dine-discovery dine-rise">
      <section id="kitchens" className="dine-browse" aria-label="Browse kitchens">
        <div className="dine-browse-top">
          <div>
            <p className="dine-eyebrow">Find your next favourite</p>
            <h1 className="dine-display">{coords ? "Good things, close by." : "A taste of the city."}</h1>
          </div>
          <label className="dine-market-search">
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.5" className="size-5" aria-hidden="true"><circle cx="10.5" cy="10.5" r="6.5" /><path d="m16 16 4.5 4.5" /></svg>
            <span className="sr-only">Search these kitchens by name, cuisine or area</span>
            <input type="search" value={query} onChange={(event) => setQuery(event.target.value)} placeholder="Search kitchens or cuisines" />
          </label>
        </div>
        <div className="dine-filter-row" role="group" aria-label="Filter kitchens">
          {FILTERS.map((item) => <button key={item.value} type="button" aria-pressed={filter === item.value} onClick={() => setFilter(item.value)} className="dine-filter dine-focus">{item.label}</button>)}
          <span className="dine-browse-area">{market?.located ? `Recommendations within ${market.radius_km} km` : "Browsing Hyderabad"}</span>
        </div>
        {failed ? (
          <Notice title="The kitchens are taking a moment.">
            <p>We couldn&rsquo;t load them just now. Give it another try.</p>
            <button type="button" className="dine-editorial-link dine-focus" onClick={() => { setFailed(false); setAttempt((value) => value + 1); }}>Try again <span aria-hidden="true">↻</span></button>
          </Notice>
        ) : !market ? <Skeleton /> : rails.length === 0 ? (
          <Notice title={filtering ? "A different craving, perhaps?" : "We’re still getting to know this neighbourhood."}>
            <p>{filtering ? "No kitchens in this selection match those filters." : market.located ? `No kitchens on NOKVO within ${market.browse_km} km yet. The assistant can help you explore the city.` : "More kitchens will be joining NOKVO soon."}</p>
            {filtering ? <button type="button" className="dine-editorial-link dine-focus" onClick={() => { setQuery(""); setFilter("all"); }}>Clear filters <span aria-hidden="true">↗</span></button> : <button type="button" className="dine-editorial-link dine-focus" onClick={onAsk}>Ask NOKVO <span aria-hidden="true">↗</span></button>}
          </Notice>
        ) : (
          <div className="dine-collections">
            <p className="sr-only" role="status">{rails.reduce((count, rail) => count + rail.cards.length, 0)} kitchen listings in this selection.</p>
            {rails.map((rail, index) => <Rail key={rail.key} rail={rail} index={index} />)}
          </div>
        )}
      </section>
      <section className={`dine-hero ${featured ? "dine-hero-with-kitchen" : ""}`} aria-labelledby="discovery-heading">
        <div className="dine-hero-copy">
          <p className="dine-eyebrow">Hyderabad, served your way</p>
          <h2 id="discovery-heading" className="dine-display">Something worth<br /><em>staying in for.</em></h2>
          <p className="dine-hero-description">Find a kitchen you&rsquo;ll come back to.<br />Order directly on WhatsApp. Make yourself at home.</p>
          <a href="#kitchens" className="dine-editorial-link dine-focus">Back to the kitchens <span aria-hidden="true">↑</span></a>
          <div className="dine-hero-note"><span aria-hidden="true">01 — 02 — 03</span> Find it. Message. Enjoy.</div>
        </div>
        {featured && (
          <div className="dine-hero-feature">
            <p className="dine-eyebrow">{featuredRail?.is_recommendation ? "A kitchen near you" : "Meet a Hyderabad kitchen"}</p>
            <MarketCard card={featured} featured />
          </div>
        )}
      </section>
      <aside className="dine-concierge-invite">
        <div><p className="dine-eyebrow">A little help choosing</p><h2 className="dine-display">Good taste. Yours.</h2><p>A craving, a budget, a dinner for two. Tell NOKVO what you have in mind.</p></div>
        <button type="button" className="dine-primary dine-focus" onClick={onAsk}>Help me choose <span aria-hidden="true">↗</span></button>
      </aside>
    </div>
  );
}

function Notice({ title, children }: { title: string; children: React.ReactNode }) {
  return <div className="dine-market-notice" role="status"><h3 className="dine-display">{title}</h3>{children}</div>;
}
function Skeleton() {
  return <div className="dine-kitchen-grid dine-market-skeleton" role="status"><span className="sr-only">Finding kitchens…</span>{[0, 1, 2].map((card) => <div key={card} aria-hidden="true"><div className="dine-skeleton aspect-[4/3]" /><div className="dine-skeleton mt-5 h-6 w-3/4" /><div className="dine-skeleton mt-3 h-3 w-1/2" /></div>)}</div>;
}
