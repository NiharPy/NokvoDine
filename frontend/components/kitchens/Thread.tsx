"use client";

import { useEffect, useRef, useState, useSyncExternalStore } from "react";
import {
  ArrowLeft,
  Camera,
  CheckCheck,
  Mic,
  MoreVertical,
  Paperclip,
  Phone,
  RotateCcw,
  Smile,
  Store,
  Video,
} from "lucide-react";

/**
 * The hero's argument, which is a WhatsApp conversation.
 *
 * ⚠️ THE MOST CHARACTERISTIC THING IN THIS PRODUCT'S WORLD IS A THREAD, so the
 * hero is one rather than a screenshot of a dashboard. It plays ONCE, when it
 * scrolls into view, and then rests: a loop would make the page restless and
 * would still be looping in the corner of the eye while somebody reads the
 * form at the bottom.
 *
 * An illustrative menu conversation. Show a food subtotal, not a final bill:
 * delivery and tax depend on the restaurant and the customer's address.
 */

type Bubble =
  | { kind: "guest"; at: number; text: string }
  | { kind: "agent"; at: number; text: string }
  | {
      kind: "card";
      at: number;
      lines: { label: string; amount: string }[];
      total: { label: string; amount: string };
      note: string;
    };

const CONVERSATION: Bubble[] = [
  { kind: "guest", at: 0, text: "do you have anything not too spicy? for two people" },
  {
    kind: "agent",
    at: 1400,
    text:
      "Yes — the Malabar prawn curry is mild, and I can send the paneer tikka roll without the green chilli. Either one feeds two with a rice.",
  },
  { kind: "guest", at: 3400, text: "roll, two of them. and one curry" },
  {
    kind: "card",
    at: 5100,
    lines: [
      { label: "Paneer tikka roll · no chilli", amount: "2 × ₹260" },
      { label: "Malabar prawn curry", amount: "₹320" },
    ],
    total: { label: "Food subtotal", amount: "₹840" },
    note: "Delivery and applicable tax shown at checkout",
  },
  {
    kind: "agent",
    at: 6900,
    text: "Share your delivery address and I'll confirm the full total before you pay.",
  },
];

/** How long the dots show before the message they precede. */
const TYPING_LEAD = 950;

/**
 * Whether the reader has asked for less motion.
 *
 * ⚠️ `useSyncExternalStore` RATHER THAN READING `matchMedia` IN AN EFFECT AND
 * CALLING `setState`. The media query is external state that React has to stay
 * in sync with, which is exactly what this hook is for — and the effect
 * version is a lint error in this repo (`react-hooks/set-state-in-effect`)
 * because it renders once with the wrong answer and then again with the right
 * one. The server snapshot is `false`: there is no media query during a
 * prerender, and assuming motion is wanted means the markup matches what the
 * majority of readers get, with the subscription correcting it on the client
 * before anything animates.
 */
function usePrefersReducedMotion(): boolean {
  return useSyncExternalStore(
    (onChange) => {
      const query = window.matchMedia("(prefers-reduced-motion: reduce)");
      query.addEventListener("change", onChange);
      return () => query.removeEventListener("change", onChange);
    },
    () => window.matchMedia("(prefers-reduced-motion: reduce)").matches,
    () => false,
  );
}

export default function Thread() {
  const [replay, setReplay] = useState(0);

  return (
    <figure className="mx-auto w-full max-w-[27rem]">
      <Conversation key={replay} />
      <figcaption className="mt-4 flex items-start justify-between gap-4 text-xs leading-relaxed text-kitchen-ink-2">
        <span className="max-w-[29ch]">
          An example order on your restaurant&rsquo;s WhatsApp number.
        </span>
        <button
          type="button"
          onClick={() => setReplay((value) => value + 1)}
          className="kitchen-focus flex size-9 shrink-0 items-center justify-center rounded-full border border-kitchen-hairline-2 transition-colors hover:bg-kitchen-paper-2"
          aria-label="Replay conversation"
          title="Replay conversation"
        >
          <RotateCcw size={16} aria-hidden="true" />
        </button>
      </figcaption>
    </figure>
  );
}

function Conversation() {
  const frame = useRef<HTMLDivElement>(null);
  const [played, setPlayed] = useState(1);
  const [typing, setTyping] = useState(false);
  const reduced = usePrefersReducedMotion();

  // Reduced motion is not "the same animation, faster" — the conversation is
  // simply already there. Derived rather than pushed into state, so nothing
  // has to be set from an effect to arrive at it.
  const shown = reduced ? CONVERSATION.length : played;

  useEffect(() => {
    const node = frame.current;
    node?.scrollTo({ top: node.scrollHeight, behavior: reduced ? "instant" : "smooth" });
  }, [shown, typing, reduced]);

  useEffect(() => {
    const node = frame.current;
    if (!node) return;
    if (reduced || !("IntersectionObserver" in window)) return;

    const timers: ReturnType<typeof setTimeout>[] = [];

    const play = () => {
      CONVERSATION.forEach((bubble, index) => {
        if (bubble.kind !== "guest" && bubble.at > 0) {
          timers.push(
            setTimeout(() => setTyping(true), Math.max(0, bubble.at - TYPING_LEAD)),
          );
        }
        timers.push(
          setTimeout(() => {
            setTyping(false);
            setPlayed(index + 1);
          }, bubble.at + 450),
        );
      });
    };

    const observer = new IntersectionObserver(
      (entries) => {
        entries.forEach((entry) => {
          if (!entry.isIntersecting) return;
          play();
          observer.disconnect();
        });
      },
      { threshold: 0.35 },
    );
    observer.observe(node);

    return () => {
      observer.disconnect();
      timers.forEach(clearTimeout);
    };
  }, [reduced]);

  return (
    <div
      /* ⚠️ MUTED TO GREYSCALE ON PURPOSE (§247), AND IT IS NO LONGER TRYING
         TO BE A SCREENSHOT. This was WhatsApp's own palette — #075e54 header,
         #efeae2 field, #d9fdd3 bubbles, Arial — which made it the loudest
         object on the page by a wide margin and the only saturated thing on a
         monochrome surface. It now reads as a DRAWING of a conversation: the
         page's own face, hairlines instead of shadows, and exactly one colour
         left (the diner's message), because the diner ordering in their own
         words is the single thing this mock exists to show. */
      className="overflow-hidden rounded-2xl border border-kitchen-hairline-2 bg-kitchen-paper text-kitchen-ink [color-scheme:light]"
      role="region"
      aria-label="Example WhatsApp conversation with Spice Route Kitchen"
    >
        <div className="flex h-[4.5rem] items-center gap-2 border-b border-kitchen-hairline px-4 sm:gap-3 sm:px-5">
          <ArrowLeft size={20} className="shrink-0 text-kitchen-ink-3" aria-hidden="true" />
          <span className="grid size-10 shrink-0 place-items-center rounded-full bg-kitchen-paper-2 text-kitchen-ink-2" aria-hidden="true">
            <Store size={23} strokeWidth={1.7} />
          </span>
          <div className="min-w-0 flex-1">
            <p className="truncate text-[14px] leading-5 font-semibold sm:text-[15px]">Spice Route Kitchen</p>
            <p className="text-[11px] leading-4 text-kitchen-ink-3">
              {typing && !reduced ? "typing..." : "Business account"}
            </p>
          </div>
          <div className="flex shrink-0 items-center gap-4 text-kitchen-ink-3" aria-hidden="true">
            <Video size={20} className="hidden min-[380px]:block" />
            <Phone size={17} className="hidden sm:block" />
            <MoreVertical size={20} />
          </div>
        </div>

        {/* Keep the hero stable while preserving scroll access to earlier messages. */}
        <div
          ref={frame}
          className="h-[25rem] overflow-y-auto overscroll-contain px-4 py-5 [scrollbar-width:thin] [scrollbar-color:#d4d4d4_transparent] sm:px-5"
          tabIndex={0}
          aria-label="Conversation messages"
        >
          <div className="flex min-h-full flex-col gap-2">
            <span className="mb-2 self-center rounded-full bg-kitchen-paper-2 px-3 py-1.5 text-[10px] font-medium tracking-[0.12em] text-kitchen-ink-3">
              TODAY
            </span>
          {CONVERSATION.slice(0, shown).map((bubble, index) =>
            bubble.kind === "card" ? (
              <div
                key={index}
                className="kitchen-arrive w-[90%] shrink-0 self-start rounded-xl rounded-tl-sm border border-kitchen-hairline-2 bg-kitchen-paper px-3.5 pt-3 pb-2"
              >
                <p className="mb-2 text-[13px] font-semibold">Your order</p>
                {bubble.lines.map((line) => (
                  <div
                    key={line.label}
                    className="flex justify-between gap-3 text-[12px] leading-[18px] not-first:mt-1"
                  >
                    <span className="min-w-0">{line.label}</span>
                    <span className="shrink-0 tabular-nums">{line.amount}</span>
                  </div>
                ))}
                <div className="my-2.5 h-px bg-kitchen-hairline" />
                <div className="flex justify-between gap-3 text-[13px] font-semibold">
                  <span>{bubble.total.label}</span>
                  <span className="tabular-nums">{bubble.total.amount}</span>
                </div>
                <p className="mt-2 text-[10px] leading-[15px] text-kitchen-ink-3">
                  {bubble.note}
                </p>
                <MessageTime />
              </div>
            ) : (
              <div
                key={index}
                className={
                  bubble.kind === "guest"
                    ? // The one colour on the whole page.
                      "kitchen-arrive relative max-w-[87%] shrink-0 self-end rounded-xl rounded-tr-sm border border-kitchen-green-edge bg-kitchen-green px-3 pt-2 pb-1"
                    : "kitchen-arrive relative max-w-[87%] shrink-0 self-start rounded-xl rounded-tl-sm border border-kitchen-hairline-2 bg-kitchen-paper px-3 pt-2 pb-1"
                }
              >
                <p className="text-[13px] leading-[18px]">{bubble.text}</p>
                <MessageTime outgoing={bubble.kind === "guest"} />
              </div>
            ),
          )}

          {typing && !reduced ? (
            <div
              className="flex h-8 w-12 shrink-0 items-center justify-center gap-1 self-start rounded-xl rounded-tl-sm border border-kitchen-hairline-2 bg-kitchen-paper"
              aria-hidden="true"
            >
              <i className="kitchen-tap size-1.5 rounded-full bg-kitchen-ink-3" />
              <i className="kitchen-tap size-1.5 rounded-full bg-kitchen-ink-3 [animation-delay:160ms]" />
              <i className="kitchen-tap size-1.5 rounded-full bg-kitchen-ink-3 [animation-delay:320ms]" />
            </div>
          ) : null}
          </div>
        </div>
        <div className="flex h-16 items-center gap-2 border-t border-kitchen-hairline px-3 pb-2 pt-2" aria-hidden="true">
          <div className="flex h-11 min-w-0 flex-1 items-center gap-3 rounded-full border border-kitchen-hairline-2 px-3.5 text-kitchen-ink-3">
            <Smile size={22} className="shrink-0" />
            <span className="min-w-0 flex-1 text-[14px]">Message</span>
            <Paperclip size={20} className="shrink-0 -rotate-45" />
            <Camera size={21} className="shrink-0" />
          </div>
          {/* Outlined, not filled. A filled circle here would be a second
              black object on a page that spends its black once. */}
          <span className="grid size-11 shrink-0 place-items-center rounded-full border border-kitchen-hairline-2 text-kitchen-ink-2">
            <Mic size={22} />
          </span>
        </div>
    </div>
  );
}

function MessageTime({ outgoing = false }: { outgoing?: boolean }) {
  return (
    <span className="mt-0.5 flex h-3.5 items-center justify-end gap-1 text-[9px] leading-none text-kitchen-ink-3">
      <span>8:41 pm</span>
      {outgoing ? <CheckCheck size={15} aria-label="Read" /> : null}
    </span>
  );
}
