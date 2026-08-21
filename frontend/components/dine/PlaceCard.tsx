"use client";

import Image from "next/image";
import { useEffect, useRef, useState } from "react";

import { DemoBadge, VegMark } from "@/components/dine/Marks";
import {
  CheckIcon,
  ChevronDownIcon,
  ChevronRightIcon,
  ExternalLinkIcon,
  ShareIcon,
  WhatsAppGlyph,
} from "@/components/dine/Icons";
import {
  describeReason,
  fetchPlaceMenu,
  handoffUrl,
  type Place,
  type PlaceDish,
  type PlacesData,
} from "@/lib/dine/places";
import { formatPaise } from "@/lib/money";

/**
 * One kitchen, with the dishes that matched the diner's craving.
 *
 * THE CARD IS THE ANSWER, and the prose above it is the commentary. That is
 * the inversion this component exists for: `/dine` used to reply about
 * restaurants a diner could not see, name or reach.
 *
 * Every card ends in one action — messaging that kitchen on WhatsApp — because
 * that is the only thing this surface can actually do. `/dine` takes no orders
 * (README §29, §31); it finds the kitchen, and the kitchen's own agent takes
 * it from there.
 *
 * NOTHING IS SENT FROM A TAP. `wa.me` opens the conversation with the message
 * already typed and the diner presses send themselves.
 */
export function PlaceCard({
  place,
  data,
  onAsk,
}: {
  place: Place;
  /** The resolved craving, so the card can say why it is on the screen. */
  data: PlacesData;
  /** Fallback for a kitchen with no WhatsApp number — never a dead control. */
  onAsk: (text: string) => void;
}) {
  const [extra, setExtra] = useState<PlaceDish[] | null>(null);
  const [loading, setLoading] = useState(false);
  const [failed, setFailed] = useState(false);

  const hidden = place.dish_count - place.dishes.length;
  const shown = extra ?? place.dishes;

  function expand() {
    if (extra || loading) return;
    setLoading(true);
    void fetchPlaceMenu(place.slug).then((dishes) => {
      setLoading(false);
      if (dishes) setExtra(dishes);
      // A failed expand hides the control rather than showing an error. The
      // card still works: its whole purpose is the WhatsApp button, and a red
      // line inside it would make a working handoff look broken.
      else setFailed(true);
    });
  }

  return (
    <article className="dine-card overflow-hidden">
      <header className="flex items-start gap-3 p-3.5 pb-3">
        <Monogram place={place} />
        <div className="min-w-0 flex-1">
          <div className="flex items-start justify-between gap-2">
            {/* Instrument Serif, via `.dine-display` and never the
                `font-dine-display` utility — globals.css records why that
                token resolves to nothing outside this route's wrapper. */}
            <h3 className="dine-display min-w-0 text-[17.5px] leading-[1.2] text-dine-ink">
              {place.name}
            </h3>
            <OpenState place={place} />
          </div>
          <p className="mt-1 flex flex-wrap items-center gap-x-1.5 gap-y-1 text-[11.5px] leading-none text-dine-ink-3">
            {[
              place.cuisine,
              place.locality,
              place.distance_km !== null ? `${place.distance_km} km` : null,
              // "prep", explicitly. `prep_time_minutes` is how long the
              // KITCHEN takes, and a bare "~40 min" on a restaurant card is
              // read as a delivery estimate by every diner who has used a
              // food app — a number this surface does not have and could not
              // honestly produce.
              `~${place.prep_time_minutes} min prep`,
            ]
              .filter(Boolean)
              .map((bit, i) => (
                <span key={bit as string} className="whitespace-nowrap">
                  {i > 0 && <span className="mr-1.5 text-dine-line">·</span>}
                  {bit}
                </span>
              ))}
            {place.is_demo && <DemoBadge />}
          </p>
        </div>
      </header>

      {/* THE REASON, immediately above the evidence for it.
          Without this line the card shows a kitchen and three dishes and
          leaves the diner to infer that the dishes are why the kitchen is
          here. The label names the search; the rows below are the answer. */}
      <p className="flex items-baseline gap-2 border-t border-dine-line/60 px-3.5 py-2">
        <span className="shrink-0 text-[9.5px] font-semibold tracking-[0.12em] text-dine-ink-3 uppercase">
          Why
        </span>
        <span className="min-w-0 flex-1 truncate text-[12px] font-medium text-dine-brand-dim">
          {describeReason(place, data)}
        </span>
      </p>

      <ul className="border-t border-dine-line/40">
        {shown.map((dish) => (
          <DishRow key={dish.id} place={place} dish={dish} onAsk={onAsk} />
        ))}
      </ul>

      {hidden > 0 && !extra && !failed && (
        <button
          type="button"
          onClick={expand}
          disabled={loading}
          className="dine-focus flex w-full items-center gap-1.5 border-t border-dine-line/60 px-3.5 py-2.5 text-[12.5px] font-medium text-dine-brand-dim transition-colors hover:bg-dine-surface-2 disabled:opacity-60"
        >
          <ChevronDownIcon className="size-3.5" />
          {/* "See the full menu", not "N more".
              `dish_count` counts what MATCHED the craving, and expanding
              fetches the whole menu — so "1 more" on a kitchen whose menu has
              five other dishes was a promise the tap did not keep. The count
              is a fact about the search; the label has to be a fact about the
              button. */}
          {loading ? "Loading the menu…" : "See the full menu"}
        </button>
      )}

      <footer className="flex items-center gap-2 border-t border-dine-line/60 p-3">
        <Handoff place={place} onAsk={onAsk} />
        <ShareButton place={place} />
      </footer>
    </article>
  );
}

/**
 * The identity tile.
 *
 * There is no restaurant image in the schema — no column, no fixture, nothing
 * to fall back to — so the card cannot lead with a photo and must not leave a
 * grey box where one would be. The initial on the brand ramp is the honest
 * version of a logo nobody has uploaded.
 *
 * The gradient ANGLE varies per slug and the hue never does. Four kitchens in
 * one answer should be four distinguishable objects, but four different hues
 * would imply a category that does not exist.
 */
function Monogram({ place }: { place: Place }) {
  let hash = 0;
  for (const char of place.slug) hash = (hash * 31 + char.charCodeAt(0)) % 360;

  return (
    <span
      className="dine-tile dine-display grid size-11 shrink-0 place-items-center rounded-[12px] text-[19px] leading-none shadow-[var(--dine-shadow-brand)]"
      style={{ ["--dine-tile-angle" as string]: `${hash}deg` }}
      aria-hidden="true"
    >
      {place.name.charAt(0).toUpperCase()}
    </span>
  );
}

/**
 * Open, or when it opens — and silent when nobody has said.
 *
 * `open_now` is nullable on purpose, and collapsing that to "closed" would
 * mark every restaurant created before opening hours existed as shut.
 */
function OpenState({ place }: { place: Place }) {
  if (!place.accepts_orders) {
    return <span className="dine-pill dine-pill-shut">Paused</span>;
  }
  if (place.open_now === null) return null;
  if (place.open_now) {
    return (
      <span className="dine-pill dine-pill-open">
        <span className="size-1.5 rounded-full bg-current" />
        Open now
      </span>
    );
  }
  return (
    <span className="dine-pill dine-pill-shut">
      {place.opens_at ? `Opens ${place.opens_at}` : "Closed"}
    </span>
  );
}

/**
 * One dish, and the whole row is the tap target.
 *
 * A diner who scrolled to a dish has already chosen; making them find a
 * separate button afterwards is a step that exists only because it was easier
 * to build. The message it opens NAMES that dish, so the kitchen does not have
 * to begin by asking what they want — which is the work discovery just did.
 */
function DishRow({
  place,
  dish,
  onAsk,
}: {
  place: Place;
  dish: PlaceDish;
  onAsk: (text: string) => void;
}) {
  const url = handoffUrl(place, dish);

  const body = (
    <>
      {/* A tinted ground under the photo, not a transparent gap. The image is
          a remote blob on a phone connection, so there is always a moment
          before it paints — and an empty 40px hole in the middle of a row
          reads as a broken card rather than as a loading one. It also covers
          the image failing outright, which needs no separate handling. */}
      {dish.image_url && (
        <Image
          src={dish.image_url}
          alt=""
          width={40}
          height={40}
          className="size-10 shrink-0 rounded-[8px] bg-dine-surface-2 object-cover"
        />
      )}
      <VegMark veg={dish.veg} className="mt-[3px]" />
      <span className="min-w-0 flex-1">
        <span className="flex items-baseline gap-2">
          <span className="min-w-0 flex-1 truncate text-[14px] font-medium text-dine-ink">
            {dish.name}
          </span>
          {/* THE NAME WINS THE LINE. At 390px the word "Popular" competed with
              the dish name and the price for one row, and the name is what
              lost — "Chicken Bir…" tells a diner nothing. Below `sm` the
              signal survives as the dot, which costs almost no width. */}
          {dish.popular && (
            <>
              <span className="hidden shrink-0 text-[10px] font-semibold tracking-[0.08em] text-dine-brand-dim uppercase sm:inline">
                Popular
              </span>
              <span
                className="size-1.5 shrink-0 rounded-full bg-dine-brand-dim sm:hidden"
                aria-label="Popular"
                title="Popular"
              />
            </>
          )}
          <span className="dine-price shrink-0 text-[13.5px] text-dine-ink-2">
            {formatPaise(dish.price_paise)}
          </span>
        </span>
        {dish.description && (
          <span className="dine-clamp-1 mt-0.5 block text-[12px] leading-snug text-dine-ink-3">
            {dish.description}
          </span>
        )}
      </span>
      {/* SAY THAT THE ROW GOES SOMEWHERE. Tapping it opens WhatsApp with this
          dish already named, which is the single most useful thing on the
          card — and nothing on the row admitted it. WhatsApp's own glyph
          rather than a chevron, because it promises WHERE the tap lands; the
          fallback row goes to the assistant instead and gets the chevron. */}
      <span className="mt-[3px] shrink-0 text-dine-ink-3 transition-colors group-hover/dish:text-dine-brand-dim">
        {url ? (
          <WhatsAppGlyph className="size-4" />
        ) : (
          <ChevronRightIcon className="size-4" />
        )}
      </span>
    </>
  );

  const shell =
    "dine-dish-row dine-focus group/dish flex w-full items-start gap-2.5 px-3.5 py-2.5 text-left";

  // A kitchen with no number is not a dead row: the question goes back to the
  // assistant instead. Same fallback the search dropdown already uses.
  return (
    <li className="border-b border-dine-line/40 last:border-b-0">
      {url ? (
        <a href={url} target="_blank" rel="noopener noreferrer" className={shell}>
          {body}
        </a>
      ) : (
        <button
          type="button"
          onClick={() => onAsk(`Tell me about the ${dish.name} at ${place.name}.`)}
          className={shell}
        >
          {body}
        </button>
      )}
    </li>
  );
}

/** The card's one real action. */
function Handoff({
  place,
  onAsk,
}: {
  place: Place;
  onAsk: (text: string) => void;
}) {
  const url = handoffUrl(place);

  if (!url) {
    return (
      <button
        type="button"
        onClick={() => onAsk(`Tell me more about ${place.name}.`)}
        className="dine-focus flex-1 rounded-dine-pill border border-dine-line px-4 py-2 text-[13.5px] font-medium text-dine-ink-2 transition-colors hover:border-dine-brand hover:text-dine-ink"
      >
        Ask about this kitchen
      </button>
    );
  }

  return (
    <a
      href={url}
      target="_blank"
      rel="noopener noreferrer"
      className="dine-brand-gradient dine-focus flex flex-1 items-center justify-center gap-2 rounded-dine-pill px-4 py-2 text-[13.5px] font-semibold text-dine-brand-ink shadow-[var(--dine-shadow-brand)] transition-all duration-200 hover:brightness-105 active:scale-[0.98]"
    >
      <WhatsAppGlyph className="size-4" />
      Message on WhatsApp
      <ExternalLinkIcon className="size-3.5 opacity-70" />
    </a>
  );
}

/**
 * Send a kitchen to whoever you are eating with.
 *
 * `navigator.share` where it exists — which is where it matters, since deciding
 * where to eat is a group activity conducted on phones — and the clipboard
 * everywhere else, with the same 1600ms confirmation the copy control uses.
 */
function ShareButton({ place }: { place: Place }) {
  const [done, setDone] = useState(false);
  const timer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);

  useEffect(() => () => clearTimeout(timer.current), []);

  const summary = [
    place.name,
    [place.cuisine, place.locality].filter(Boolean).join(" · "),
    handoffUrl(place) ?? "",
  ]
    .filter(Boolean)
    .join("\n");

  function share() {
    if (navigator.share) {
      void navigator.share({ title: place.name, text: summary }).catch(() => undefined);
      return;
    }
    void navigator.clipboard
      .writeText(summary)
      .then(() => {
        setDone(true);
        timer.current = setTimeout(() => setDone(false), 1600);
      })
      .catch(() => undefined);
  }

  return (
    <button
      type="button"
      onClick={share}
      aria-label={done ? "Copied" : `Share ${place.name}`}
      title={done ? "Copied" : "Share"}
      className="dine-focus grid size-9 shrink-0 place-items-center rounded-dine-pill border border-dine-line text-dine-ink-3 transition-colors hover:border-dine-ink-3 hover:text-dine-ink-2"
    >
      {done ? (
        <CheckIcon className="size-4 text-dine-veg" />
      ) : (
        <ShareIcon className="size-4" />
      )}
    </button>
  );
}
