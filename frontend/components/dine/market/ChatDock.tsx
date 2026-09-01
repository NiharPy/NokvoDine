"use client";

import { useChat } from "@ai-sdk/react";
import type { UIMessage } from "ai";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";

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
 * The concierge, docked.
 *
 * ⚠️ THIS IS THE OLD `/dine` PAGE, MOVED RATHER THAN REWRITTEN. Every rule the
 * thread already learned is still here and still load-bearing: autoscroll
 * follows and does not drag, the pin threshold, `scrollTo` on the element
 * instead of `scrollIntoView` on a child, only the newest message offering
 * options, the empty-shell check that used to throw away a message already
 * carrying four kitchens. Those were paid for; moving the component must not
 * quietly unlearn them.
 *
 * ⚠️ AND THE `h-dvh` / `min-h-0` DISCIPLINE MOVED IN HERE WITH IT. The layout
 * used to hold the whole page to a definite height so the composer never fell
 * below the fold. A marketplace has to scroll, so the page cannot do that any
 * more — but the SHEET still must, and it is where that constraint was
 * actually solving a problem. `max-h-[min(38rem,80dvh)]` plus `min-h-0` on the
 * scroller gives every `flex-1` beneath it something definite to divide up.
 *
 * ⚠️ IT IS NEVER GATED ON LOCATION. The marketplace waits for coordinates; this
 * does not. Requiring them would make a stranger's first message fail on the
 * one surface built for strangers (`app/chat/api.py:57`), and the chat has
 * always worked without them.
 */

const OPENERS = [
  "Best biryani near me",
  "Something spicy, under ₹400",
  "Vegetarian dinner for two",
  "A light dinner, nothing heavy",
];

/** How close to the bottom still counts as "following along". */
const PIN_THRESHOLD_PX = 80;

export function ChatDock({
  coords,
  onGrantCoords,
}: {
  coords?: Coords;
  onGrantCoords: (coords: Coords) => void;
}) {
  const [open, setOpen] = useState(false);

  const transport = useMemo(() => dineTransport(coords), [coords]);
  const {
    messages,
    sendMessage,
    status,
    error,
    stop,
    setMessages,
    regenerate,
    clearError,
  } = useChat({ transport });

  const [draft, setDraft] = useState("");
  const [pinned, setPinned] = useState(true);
  const scroller = useRef<HTMLDivElement | null>(null);
  const seenCount = useRef(0);

  const busy = status === "submitted" || status === "streaming";

  /**
   * AUTOSCROLL FOLLOWS, IT DOES NOT DRAG. Scrolling up to re-read an answer
   * must not be undone by the next token; scrolling away unpins, and the pill
   * in the corner is how you come back.
   */
  useEffect(() => {
    const el = scroller.current;
    if (!el || !pinned || !open) return;

    const isNewTurn = messages.length !== seenCount.current;
    seenCount.current = messages.length;

    el.scrollTo({
      top: el.scrollHeight,
      // Smooth for a new turn, instant for the tokens inside one: animating
      // every delta at 30/second makes a streaming thread feel like it is
      // vibrating.
      behavior: isNewTurn && !prefersReducedMotion() ? "smooth" : "auto",
    });
  }, [messages, status, pinned, open]);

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
      setOpen(true);
      if (error) clearError();
      void sendMessage({ text: value });
    },
    [busy, error, clearError, sendMessage],
  );

  function newThread() {
    stop();
    if (error) clearError();
    setMessages([]);
    setDraft("");
    setPinned(true);
  }

  // The turn in flight, if there is one. An assistant message exists from the
  // moment routing lands — before any text — so "is it thinking?" is a question
  // about content, not about whether a message object is present.
  const last = messages.at(-1);
  const awaiting = busy && (last?.role === "user" || textOf(last) === "");
  const failure = error ? describeError(error) : undefined;

  return (
    <>
      {/* The scrim only exists once the sheet is open, and closing on it is
          the gesture people already expect from a bottom sheet. */}
      {open && (
        <button
          type="button"
          aria-label="Close the assistant"
          onClick={() => setOpen(false)}
          className="fixed inset-0 z-30 cursor-default bg-dine-ink/25 backdrop-blur-[2px] motion-safe:animate-[dine-fade_var(--dine-dur-base)_var(--dine-ease)]"
        />
      )}

      <div
        className="pointer-events-none fixed inset-x-0 bottom-0 z-40 flex justify-center px-3"
        style={{ paddingBottom: "calc(0.75rem + env(safe-area-inset-bottom))" }}
      >
        <div
          /* ⚠️ NO `overflow-hidden`, DELIBERATELY. The composer's type-ahead
             panel is `absolute bottom-full` — it opens UPWARD, out of this
             box — so clipping here would hide the search results behind the
             dock's own top edge. Nothing inside paints its own background, so
             the rounded corners hold without it. */
          className={`pointer-events-auto flex w-full flex-col border border-dine-line bg-dine-panel shadow-[var(--dine-shadow-panel),0_18px_50px_-12px_oklch(0.35_0.03_60/0.28)] transition-[max-width,border-radius] duration-[var(--dine-dur-base)] ${
            open
              ? "max-w-[46rem] rounded-dine-sheet"
              : "max-w-[32rem] rounded-dine-pill"
          }`}
        >
          {open && (
            <>
              <header className="flex items-center gap-3 border-b border-dine-line/70 px-4 py-2.5">
                <p className="min-w-0 flex-1 truncate text-[13px] font-medium text-dine-ink-2">
                  Ask NOKVO
                </p>
                {messages.length > 0 && (
                  <button
                    type="button"
                    onClick={newThread}
                    className="dine-focus inline-flex items-center gap-1.5 rounded-dine-pill border border-dine-line px-2.5 py-1 text-[12px] font-medium text-dine-ink-2 transition-colors hover:border-dine-brand hover:text-dine-ink"
                  >
                    <PlusIcon className="size-3.5" />
                    New
                  </button>
                )}
                <button
                  type="button"
                  onClick={() => setOpen(false)}
                  aria-label="Collapse"
                  className="dine-focus rounded-dine-pill p-1.5 text-dine-ink-3 transition-colors hover:text-dine-ink"
                >
                  <ChevronDownIcon className="size-4" />
                </button>
              </header>

              <div className="relative flex min-h-0 flex-col">
                <div
                  ref={scroller}
                  onScroll={onScroll}
                  role="log"
                  aria-live="polite"
                  aria-busy={busy}
                  className="dine-scroll max-h-[min(38rem,62dvh)] min-h-[9rem] flex-1 overflow-y-auto overscroll-contain px-4 py-4"
                >
                  {messages.length === 0 && !failure ? (
                    <Openers onPick={submit} />
                  ) : (
                    <div className="flex flex-col gap-6">
                      {messages.map((message) => {
                        const text = textOf(message);
                        const found = placesOf(message);
                        // ⚠️ The cards arrive BEFORE the first token, so
                        // "empty" is not a question about text alone. Asking
                        // only about text here throws away a message already
                        // carrying four kitchens, and they never appear.
                        if (
                          message.role === "assistant" &&
                          text === "" &&
                          !found
                        ) {
                          return null;
                        }
                        return (
                          <Message
                            key={message.id}
                            role={
                              message.role === "assistant" ? "assistant" : "user"
                            }
                            text={text}
                            routing={routingOf(message)}
                            served={servedOf(message)}
                            places={found}
                            coords={coords}
                            onGrantCoords={onGrantCoords}
                            /* Only the newest message offers options. Buttons
                               from three turns back are a trap: they still look
                               tappable, and they answer a question the
                               conversation has long since moved past. */
                            options={
                              message.id === last?.id && !busy
                                ? optionsOf(message)
                                : undefined
                            }
                            addressRequested={
                              message.id === last?.id &&
                              !busy &&
                              wantsAddress(message)
                            }
                            onPickOption={submit}
                            streaming={
                              status === "streaming" && message.id === last?.id
                            }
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
                            {/* Always retry, never "sign in". `/dine` is open
                                to anyone (README §31), so there is no account a
                                diner could go and get that would fix this. */}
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
            </>
          )}

          {/* Focusing the field opens the sheet — typing a question and
              watching the answer land somewhere off-screen would be the one
              unforgivable bug in a docked assistant. `onFocusCapture` on the
              wrapper rather than a prop on `Composer`, because the composer is
              shared with nothing that wants this behaviour. */}
          <div
            onFocusCapture={() => setOpen(true)}
            className={open ? "border-t border-dine-line/70" : ""}
          >
            <Composer
              value={draft}
              onChange={setDraft}
              onSubmit={submit}
              onStop={stop}
              busy={busy}
            />
          </div>
        </div>
      </div>
    </>
  );
}

function Openers({ onPick }: { onPick: (text: string) => void }) {
  return (
    <div className="flex flex-col gap-2.5 py-1">
      <p className="text-[13px] leading-relaxed text-dine-ink-2">
        Ask the way you would ask a friend who knows every kitchen in the city —
        a craving, a budget, who you are eating with.
      </p>
      <div className="flex flex-wrap gap-2">
        {OPENERS.map((text) => (
          <button
            key={text}
            type="button"
            onClick={() => onPick(text)}
            className="dine-focus rounded-dine-pill border border-dine-line bg-dine-surface px-3 py-1.5 text-[13px] text-dine-ink-2 transition-colors hover:border-dine-brand/60 hover:text-dine-ink"
          >
            {text}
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
