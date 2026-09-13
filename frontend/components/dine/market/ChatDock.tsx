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
 * One floating composer stays mounted while the conversation expands above it.
 * Collapsing preserves the draft, selection, and any in-flight response.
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
  open,
  onOpenChange,
}: {
  coords?: Coords;
  onGrantCoords: (coords: Coords) => void;
  open: boolean;
  onOpenChange: (open: boolean) => void;
}) {
  const dock = useRef<HTMLElement | null>(null);
  const toggle = useRef<HTMLButtonElement | null>(null);
  const collapse = useCallback(() => {
    onOpenChange(false);
    toggle.current?.focus({ preventScroll: true });
  }, [onOpenChange]);

  useEffect(() => {
    if (!open) return;
    const frame = requestAnimationFrame(() => {
      const element = dock.current;
      if (element && !element.contains(document.activeElement)) {
        element.querySelector("textarea")?.focus({ preventScroll: true });
      }
    });
    const onOutsidePress = (event: PointerEvent) => {
      if (event.target instanceof Node && !dock.current?.contains(event.target)) {
        onOpenChange(false);
      }
    };
    const onEscape = (event: KeyboardEvent) => {
      // Search suggestions consume Escape first. A second press collapses.
      if (
        event.key === "Escape" &&
        !event.isComposing &&
        !event.defaultPrevented &&
        dock.current?.contains(event.target as Node)
      ) {
        event.preventDefault();
        collapse();
      }
    };
    document.addEventListener("pointerdown", onOutsidePress);
    document.addEventListener("keydown", onEscape);
    return () => {
      cancelAnimationFrame(frame);
      document.removeEventListener("pointerdown", onOutsidePress);
      document.removeEventListener("keydown", onEscape);
    };
  }, [open, onOpenChange, collapse]);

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
      onOpenChange(true);
      if (error) clearError();
      void sendMessage({ text: value });
    },
    [busy, error, clearError, sendMessage, onOpenChange],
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
    <div className="dine-assistant-stage">
      <section ref={dock} className="dine-assistant-dock" data-open={open} aria-labelledby="dine-assistant-title">
          <header className="dine-assistant-header">
            <span className="dine-assistant-spark" aria-hidden="true">✳</span>
            <div className="dine-assistant-heading">
              <h2 id="dine-assistant-title">Ask NOKVO</h2>
              <p>{busy ? "Finding something you’ll love…" : open ? "Your table. Your taste." : "What are you craving?"}</p>
            </div>
            {messages.length > 0 && open && (
              <button type="button" onClick={newThread} className="dine-assistant-new dine-focus">
                <PlusIcon className="size-4" />New
              </button>
            )}
            <button
              ref={toggle}
              type="button"
              onClick={() => {
                if (open) collapse();
                else {
                  onOpenChange(true);
                  dock.current?.querySelector("textarea")?.focus({ preventScroll: true });
                }
              }}
              aria-label={open ? "Collapse conversation" : "Expand conversation"}
              aria-expanded={open}
              aria-controls="dine-assistant-conversation"
              className="dine-assistant-toggle dine-focus"
            >
              <ChevronDownIcon className="size-[18px]" />
            </button>
          </header>
          <div id="dine-assistant-conversation" className="dine-assistant-conversation" inert={!open} aria-hidden={!open}>
            <div className="dine-assistant-reveal">
              <div className="dine-assistant-panel">
              <div className="relative flex min-h-0 flex-1 flex-col">
                <div
                  ref={scroller}
                  onScroll={onScroll}
                  role="log"
                  aria-live="polite"
                  aria-busy={busy}
                  className="dine-scroll dine-assistant-thread"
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
              </div>
            </div>
          </div>
          <div className="dine-assistant-composer">
            <Composer
              value={draft}
              onChange={setDraft}
              onSubmit={submit}
              onStop={stop}
              busy={busy}
              onFocus={() => onOpenChange(true)}
              placeholder="A craving, a kitchen, a dinner for two…"
            />
          </div>
      </section>
    </div>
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
