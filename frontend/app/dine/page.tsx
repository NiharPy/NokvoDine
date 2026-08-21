"use client";

import { useChat } from "@ai-sdk/react";
import type { UIMessage } from "ai";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import { BrandMark } from "@/components/dine/BrandMark";
import { NokvoLockup } from "@/components/Logo";
import { Composer } from "@/components/dine/Composer";
import {
  AlertIcon,
  ChevronDownIcon,
  PlusIcon,
  RefreshIcon,
} from "@/components/dine/Icons";
import { Message, Thinking } from "@/components/dine/Message";
import type { Coords, PlacesData } from "@/lib/dine/places";
import {
  describeError,
  dineTransport,
  type OptionsData,
  type RoutingData,
  type ServedData,
} from "@/lib/dine/transport";

/**
 * The central discovery surface — the one bot a diner talks to before they
 * have picked a restaurant.
 *
 * This file owns orchestration only: what is on screen in which state, and
 * where the scroll is. Everything with an opinion about how a thing looks
 * lives in `components/dine/`.
 */

const OPENERS = [
  { tag: "Nearby", text: "Best biryani near me" },
  { tag: "Budget", text: "Something spicy, under ₹400" },
  { tag: "Vegetarian", text: "Vegetarian dinner for two" },
  { tag: "Light", text: "A light dinner, nothing heavy" },
];

/** How close to the bottom still counts as "following along". */
const PIN_THRESHOLD_PX = 80;

export default function DinePage() {
  /**
   * Where the diner is, once they have said — held here rather than inside the
   * card group so it survives that group unmounting, and so every LATER turn
   * is searched with coordinates on the server rather than asking again.
   *
   * Changing it rebuilds the transport, which `useChat` picks up for the next
   * request; see `dineTransport`.
   */
  const [coords, setCoords] = useState<Coords | undefined>(undefined);

  const transport = useMemo(() => dineTransport(coords), [coords]);
  const { messages, sendMessage, status, error, stop, setMessages, regenerate, clearError } =
    useChat({ transport });

  const [draft, setDraft] = useState("");
  const [pinned, setPinned] = useState(true);
  const scroller = useRef<HTMLDivElement | null>(null);
  const seenCount = useRef(0);

  const busy = status === "submitted" || status === "streaming";

  /**
   * AUTOSCROLL FOLLOWS, IT DOES NOT DRAG.
   *
   * The previous version called `scrollIntoView` on every render, which meant
   * scrolling up to re-read an answer was undone by the next token — the thread
   * yanked itself back to the bottom while the diner was still reading it.
   * Scrolling away now unpins, and the pill in the corner is how you come back.
   *
   * `scrollTo` on the element rather than `scrollIntoView` on a child: the
   * latter walks up and scrolls every scrollable ancestor it finds, which on a
   * phone means the page itself moves under the composer.
   */
  useEffect(() => {
    const el = scroller.current;
    if (!el || !pinned) return;

    const isNewTurn = messages.length !== seenCount.current;
    seenCount.current = messages.length;

    el.scrollTo({
      top: el.scrollHeight,
      // Smooth for a new turn, instant for the tokens inside one: animating
      // every delta at 30/second is what makes a streaming thread feel like it
      // is vibrating.
      behavior: isNewTurn && !prefersReducedMotion() ? "smooth" : "auto",
    });
  }, [messages, status, pinned]);

  const onScroll = useCallback(() => {
    const el = scroller.current;
    if (!el) return;
    const distance = el.scrollHeight - el.scrollTop - el.clientHeight;
    setPinned(distance < PIN_THRESHOLD_PX);
  }, []);

  const submit = useCallback(
    (text: string) => {
      const value = text.trim();
      if (!value || busy) return;
      setDraft("");
      setPinned(true);
      if (error) clearError();
      void sendMessage({ text: value });
    },
    [busy, error, clearError, sendMessage],
  );

  const grantCoords = useCallback((next: Coords) => setCoords(next), []);

  function newThread() {
    stop();
    if (error) clearError();
    setMessages([]);
    setDraft("");
    setPinned(true);
  }

  // The turn in flight, if there is one. An assistant message exists from the
  // moment routing lands — before any text — so "is it thinking?" is a question
  // about content, not about whether a message object is present. Asking it
  // here, once, is what stops the thinking indicator being drawn twice.
  const last = messages.at(-1);
  const awaiting = busy && (last?.role === "user" || textOf(last) === "");
  const failure = error ? describeError(error) : undefined;

  return (
    <main className="flex min-h-0 flex-1 flex-col">
      <header className="flex items-center gap-3 border-b border-dine-line/70 px-4 py-3 sm:px-5">
        <div className="min-w-0 flex-1">
          {/* The lockup carries the mark AND the wordmark, so the separate
              BrandMark that used to sit beside a text heading here would be
              the mark twice. */}
          <h1>
            <NokvoLockup style={{ height: 19 }} />
          </h1>
          <p className="mt-1.5 text-[11.5px] leading-none text-dine-ink-3">
            Every kitchen in the city, one conversation
          </p>
        </div>
        {messages.length > 0 && (
          <button
            type="button"
            onClick={newThread}
            className="dine-focus inline-flex items-center gap-1.5 rounded-dine-pill border border-dine-line px-3 py-1.5 text-[12.5px] font-medium text-dine-ink-2 transition-colors hover:border-dine-brand hover:text-dine-ink"
          >
            <PlusIcon className="size-3.5" />
            New
          </button>
        )}
      </header>

      <div className="relative flex min-h-0 flex-1 flex-col">
        <div
          ref={scroller}
          onScroll={onScroll}
          role="log"
          aria-live="polite"
          aria-busy={busy}
          className="dine-scroll flex-1 overflow-y-auto overscroll-contain px-4 py-5 sm:px-5"
        >
          {messages.length === 0 && !failure ? (
            <EmptyState onPick={submit} />
          ) : (
            <div className="mx-auto flex w-full max-w-[46rem] flex-col gap-6">
              {messages.map((message) => {
                const text = textOf(message);
                const found = placesOf(message);
                // The empty shell of the answer being routed: `Thinking` is
                // already standing in for it below.
                //
                // ⚠️ The cards arrive BEFORE the first token, so "empty" is no
                // longer a question about text alone. Asking only about text
                // here throws away a message that is already carrying four
                // kitchens, and they never appear.
                if (message.role === "assistant" && text === "" && !found) {
                  return null;
                }
                return (
                  <Message
                    key={message.id}
                    role={message.role === "assistant" ? "assistant" : "user"}
                    text={text}
                    routing={routingOf(message)}
                    served={servedOf(message)}
                    places={found}
                    coords={coords}
                    onGrantCoords={grantCoords}
                    /* Only the newest message offers options. Buttons from
                       three turns back are a trap: they still look tappable,
                       and they answer a question the conversation has long
                       since moved past. */
                    options={
                      message.id === last?.id && !busy
                        ? optionsOf(message)
                        : undefined
                    }
                    addressRequested={
                      message.id === last?.id && !busy && wantsAddress(message)
                    }
                    onPickOption={submit}
                    streaming={status === "streaming" && message.id === last?.id}
                  />
                );
              })}

              {awaiting && <Thinking routing={routingOf(last)} />}

              {failure && (
                <div className="dine-rise flex gap-3 rounded-dine-card border border-dine-nonveg/35 bg-dine-nonveg/[0.07] p-4">
                  <AlertIcon className="mt-0.5 size-[18px] shrink-0 text-dine-nonveg" />
                  <div className="min-w-0 flex-1">
                    <p className="text-[14px] leading-relaxed text-dine-ink">
                      {failure.message}
                    </p>
                    {/* Always retry, never "sign in". `/dine` is open to
                        anyone (README §31), so there is no account a diner
                        could go and get that would fix anything here. */}
                    <button
                      type="button"
                      onClick={() => {
                        clearError();
                        setPinned(true);
                        void regenerate();
                      }}
                      className="dine-focus mt-2.5 inline-flex items-center gap-1.5 rounded-dine-pill border border-dine-line px-3 py-1.5 text-[12.5px] font-medium text-dine-ink-2 transition-colors hover:border-dine-ink-3 hover:text-dine-ink"
                    >
                      <RefreshIcon className="size-3.5" />
                      Try again
                    </button>
                  </div>
                </div>
              )}
            </div>
          )}
        </div>

        {!pinned && messages.length > 0 && (
          <button
            type="button"
            onClick={() => {
              setPinned(true);
              scroller.current?.scrollTo({
                top: scroller.current.scrollHeight,
                behavior: prefersReducedMotion() ? "auto" : "smooth",
              });
            }}
            className="dine-focus dine-rise absolute bottom-2 left-1/2 z-10 inline-flex -translate-x-1/2 items-center gap-1.5 rounded-dine-pill border border-dine-line bg-dine-surface/95 px-3.5 py-2 text-[12.5px] font-medium text-dine-ink-2 shadow-[var(--dine-shadow-card)] backdrop-blur transition-colors hover:text-dine-ink"
          >
            <ChevronDownIcon className="size-3.5" />
            Latest
          </button>
        )}
      </div>

      {/* The composer owns the safe-area inset, so the last tappable thing on
          the screen is never under the home indicator. */}
      <div
        className="border-t border-dine-line/70 bg-dine-panel"
        style={{ paddingBottom: "calc(0.6rem + env(safe-area-inset-bottom))" }}
      >
        <div className="mx-auto w-full max-w-[46rem]">
          <Composer
            value={draft}
            onChange={setDraft}
            onSubmit={submit}
            onStop={stop}
            busy={busy}
          />
        </div>
      </div>
    </main>
  );
}

function EmptyState({ onPick }: { onPick: (text: string) => void }) {
  return (
    <div className="mx-auto flex h-full w-full max-w-[42rem] flex-col justify-center py-8">
      <div className="dine-rise">
        <BrandMark size={46} />
        <h2 className="dine-display mt-5 text-[34px] leading-[1.1] text-dine-ink sm:text-[42px]">
          What are you in the
          <br />
          mood for tonight?
        </h2>
        <p className="mt-3 max-w-md text-[15px] leading-relaxed text-dine-ink-2">
          Ask the way you would ask a friend who knows every kitchen in the
          city — a craving, a budget, who you are eating with.
        </p>
      </div>

      <div className="mt-8 grid gap-2.5 sm:grid-cols-2">
        {OPENERS.map((opener, i) => (
          <button
            key={opener.text}
            type="button"
            onClick={() => onPick(opener.text)}
            style={{ animationDelay: `${80 + i * 70}ms` }}
            className="dine-rise dine-focus group rounded-dine-card border border-dine-line bg-dine-surface px-4 py-3 text-left transition-all duration-200 hover:-translate-y-0.5 hover:border-dine-brand/60 hover:shadow-[var(--dine-shadow-card)]"
          >
            <span className="block text-[10.5px] font-semibold tracking-[0.09em] text-dine-brand-dim uppercase">
              {opener.tag}
            </span>
            <span className="mt-1 block text-[14.5px] text-dine-ink-2 transition-colors group-hover:text-dine-ink">
              {opener.text}
            </span>
          </button>
        ))}
      </div>
    </div>
  );
}

// ------------------------------------------------------------------- helpers

function textOf(message: UIMessage | undefined): string {
  if (!message) return "";
  return message.parts
    .filter((part) => part.type === "text")
    .map((part) => (part as { text: string }).text)
    .join("");
}

function routingOf(message: UIMessage | undefined): RoutingData | undefined {
  const part = message?.parts.find((p) => p.type === "data-routing");
  return (part as { data?: RoutingData } | undefined)?.data;
}

function servedOf(message: UIMessage | undefined): ServedData | undefined {
  const part = message?.parts.find((p) => p.type === "data-served");
  return (part as { data?: ServedData } | undefined)?.data;
}

function placesOf(message: UIMessage | undefined): PlacesData | undefined {
  const part = message?.parts.find((p) => p.type === "data-places");
  return (part as { data?: PlacesData } | undefined)?.data;
}

/** The part's presence is the whole signal — it carries no data. */
function wantsAddress(message: UIMessage | undefined): boolean {
  return Boolean(message?.parts.some((p) => p.type === "data-address-request"));
}

function optionsOf(message: UIMessage | undefined): OptionsData | undefined {
  const part = message?.parts.find((p) => p.type === "data-options");
  return (part as { data?: OptionsData } | undefined)?.data;
}

/**
 * Read at call time rather than through a hook: the answer is needed inside an
 * effect and inside a click handler, and a `useSyncExternalStore` subscription
 * for a value read twice per turn is more machinery than the question deserves.
 */
function prefersReducedMotion(): boolean {
  return (
    typeof window !== "undefined" &&
    window.matchMedia("(prefers-reduced-motion: reduce)").matches
  );
}
