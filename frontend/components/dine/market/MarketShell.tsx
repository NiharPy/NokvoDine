"use client";

import { useCallback, useEffect, useState } from "react";

import { NokvoLockup } from "@/components/Logo";
import { ChatDock } from "@/components/dine/market/ChatDock";
import { LocationGate } from "@/components/dine/market/LocationGate";
import { Rail } from "@/components/dine/market/Rail";
import { fetchMarket, type Coords, type Market } from "@/lib/dine/market";

/**
 * The marketplace — the central discovery surface.
 *
 * ⚠️ THIS WAS `app/dine/page.tsx` AND IS NOW A CLIENT ISLAND UNDER IT. The
 * page is a SERVER component again, for the reason `app/(kitchens)/page.tsx`
 * states about itself: static copy has no business crossing the
 * server/client boundary. Nothing in the logic below changed in the move —
 * gate, rails, dock and coords state are as they were.
 *
 * `children` is where the page's server-rendered copy lands, INSIDE this
 * `<main>` so the document has one main landmark rather than two. It is
 * ordinary React children, so it stays server-rendered even though this file
 * is `"use client"` — a client component may render server children it was
 * handed; it just cannot import them.
 *
 * ⚠️ THIS PAGE USED TO BE THE CHAT, and the inversion is the whole change. A
 * diner arriving with no idea what they wanted was shown a blank prompt and
 * four suggestion chips, which asks them to do the hard part first. Now they
 * arrive at kitchens near them, and the concierge is a dock they reach for when
 * browsing runs out — `components/dine/market/ChatDock.tsx` holds every rule
 * the thread had already learned.
 *
 * This file owns orchestration only: which of the three states is on screen,
 * and where the coordinates live. How anything looks belongs to
 * `components/dine/`.
 *
 * WHERE THE DINER IS lives here rather than inside the gate, so it survives the
 * gate unmounting and so every LATER chat turn is searched with coordinates on
 * the server rather than asking again.
 */
export default function MarketShell({
  children,
}: {
  children?: React.ReactNode;
}) {
  const [coords, setCoords] = useState<Coords | undefined>(undefined);
  // ⚠️ SEPARATE FROM `coords`, because "has not decided yet" and "said no" are
  // different screens. Without this, declining would return the diner to the
  // gate on the next render, forever.
  const [declined, setDeclined] = useState(false);
  const [market, setMarket] = useState<Market | null>(null);
  const [failed, setFailed] = useState(false);

  const decided = coords !== undefined || declined;

  useEffect(() => {
    if (!decided) return;
    const controller = new AbortController();
    setFailed(false);
    fetchMarket(coords, controller.signal)
      .then(setMarket)
      .catch((error) => {
        if (error instanceof DOMException && error.name === "AbortError") return;
        setFailed(true);
      });
    return () => controller.abort();
  }, [decided, coords]);

  const grantCoords = useCallback((next: Coords) => setCoords(next), []);

  return (
    <main className="relative flex min-h-dvh flex-col">
      <header className="sticky top-0 z-20 border-b border-dine-line/70 bg-dine-panel/85 backdrop-blur-md">
        <div className="mx-auto flex w-full max-w-[80rem] items-center gap-3 px-4 py-3 sm:px-6">
        <div className="min-w-0 flex-1">
          {/* ⚠️ THE PAGE'S ONLY `<h1>`, AND IT HAS TEXT IN IT NOW. It used to
              wrap the lockup alone, which gave the document an `<h1>` whose
              entire content was an image — nothing for a search result to
              show and nothing for a screen reader to announce beyond the alt
              text. The visible artwork is unchanged; the heading now also
              says what the page is. `LocationGate` below was the second
              `<h1>` and is an `<h2>` for the same reason. */}
          <h1>
            <span className="sr-only">
              Order from kitchens near you in Hyderabad — NOKVO Dine
            </span>
            <NokvoLockup style={{ height: 19 }} aria-hidden="true" />
          </h1>
          <p className="mt-1.5 text-[11.5px] leading-none text-dine-ink-3">
            {market?.located
              ? `Kitchens within ${market.radius_km} km of you`
              : "Every kitchen in the city"}
          </p>
        </div>
        {coords && (
          <span className="shrink-0 rounded-dine-pill border border-dine-line px-2.5 py-1 text-[11.5px] text-dine-ink-3">
            Near you
          </span>
        )}
        </div>
      </header>

      {!decided ? (
        <LocationGate
          // The gate quotes the radius before any request has been made, so it
          // cannot read it off the response. 3 is the launch default in
          // `app/core/config.py`; if that changes and this does not, the gate
          // overstates the promise — which is why the header above reads the
          // real number back off the payload.
          radiusKm={3}
          onLocated={grantCoords}
          onDeclined={() => setDeclined(true)}
        />
      ) : (
        <Marketplace market={market} failed={failed} />
      )}

      {children}

      {/* Room for the dock, so the last rail is never trapped underneath it. */}
      <div className="h-28 shrink-0" aria-hidden="true" />

      <ChatDock coords={coords} onGrantCoords={grantCoords} />
    </main>
  );
}

function Marketplace({
  market,
  failed,
}: {
  market: Market | null;
  failed: boolean;
}) {
  if (failed) {
    return (
      <Notice>
        We couldn&rsquo;t load the kitchens just now. Reload the page, or ask
        the assistant below what you feel like eating.
      </Notice>
    );
  }
  if (!market) {
    return <Skeleton />;
  }
  if (market.rails.length === 0) {
    return (
      <Notice>
        {market.located
          ? `Nothing on NOKVO within ${market.browse_km} km of you yet. Ask the assistant below — it searches the whole city.`
          : "No kitchens on NOKVO yet."}
      </Notice>
    );
  }

  return (
    <div className="mx-auto flex w-full max-w-[80rem] flex-col gap-9 py-6">
      {market.rails.map((rail) => (
        <Rail key={rail.key} rail={rail} />
      ))}
    </div>
  );
}

function Notice({ children }: { children: React.ReactNode }) {
  return (
    <p className="mx-auto max-w-[32rem] px-6 py-20 text-center text-[15px] leading-relaxed text-dine-ink-2">
      {children}
    </p>
  );
}

/**
 * Two rails of card-shaped blocks.
 *
 * Shaped like the real thing rather than a spinner, because the marketplace is
 * a layout the eye can settle into before the data lands — and a spinner
 * teaches it nothing while it waits.
 */
function Skeleton() {
  return (
    <div className="mx-auto flex w-full max-w-[80rem] flex-col gap-9 py-6" aria-hidden="true">
      {[0, 1].map((rail) => (
        <div key={rail}>
          <div className="mb-2.5 h-5 w-40 rounded bg-dine-surface-2 px-4 sm:mx-6" />
          <div className="flex gap-3 overflow-hidden px-4 sm:px-6">
            {[0, 1, 2, 3].map((card) => (
              <div
                key={card}
                className="h-[15.5rem] w-[15.5rem] shrink-0 animate-pulse rounded-dine-card border border-dine-line bg-dine-surface"
                style={{ animationDelay: `${card * 90}ms` }}
              />
            ))}
          </div>
        </div>
      ))}
    </div>
  );
}
