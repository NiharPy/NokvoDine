"use client";

import { useEffect, useRef, useState, useSyncExternalStore } from "react";

/**
 * The hero's argument, which is a WhatsApp conversation.
 *
 * ⚠️ THE MOST CHARACTERISTIC THING IN THIS PRODUCT'S WORLD IS A THREAD, so the
 * hero is one rather than a screenshot of a dashboard. It plays ONCE, when it
 * scrolls into view, and then rests: a loop would make the page restless and
 * would still be looping in the corner of the eye while somebody reads the
 * form at the bottom.
 *
 * The order below is real behaviour rather than an idealised demo — a dietary
 * question answered from the menu, a modifier applied to one dish, a total
 * quoted from the card, and a delivery estimate that exists because the
 * courier was quoted BEFORE checkout (README §51).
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
    total: { label: "To Road No. 12", amount: "₹840" },
    note: "25–30 min · rider quoted before you pay",
  },
  {
    kind: "agent",
    at: 6900,
    text: "Kitchen has it. I'll message you when the rider picks up.",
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
  const frame = useRef<HTMLDivElement>(null);
  const [played, setPlayed] = useState(0);
  const [typing, setTyping] = useState(false);
  const reduced = usePrefersReducedMotion();

  // Reduced motion is not "the same animation, faster" — the conversation is
  // simply already there. Derived rather than pushed into state, so nothing
  // has to be set from an effect to arrive at it.
  const shown = reduced ? CONVERSATION.length : played;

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
    <div>
      <div className="kitchen-glass mx-auto w-full max-w-[27rem] overflow-hidden rounded-[14px]">
        <div className="flex items-center gap-2.5 border-b border-kitchen-hairline px-[1.15rem] py-[0.95rem]">
          <span
            className="kitchen-breathe size-1.5 shrink-0 rounded-full bg-kitchen-ink-3"
            aria-hidden="true"
          />
          <span className="text-[0.86rem] font-medium">Spice Route Kitchen</span>
          <span className="ml-auto text-[0.7rem] tracking-wide text-kitchen-ink-3 tabular-nums">
            8:41 pm
          </span>
        </div>

        {/* A fixed frame the conversation grows upward inside, rather than a
            box that gets taller as messages arrive — the page below must not
            shuffle downward five times while somebody is reading it. */}
        <div
          ref={frame}
          className="flex h-[23.5rem] flex-col justify-end gap-2.5 overflow-hidden px-[1.15rem] pt-[1.35rem] pb-6"
        >
          {CONVERSATION.slice(0, shown).map((bubble, index) =>
            bubble.kind === "card" ? (
              <div
                key={index}
                className="kitchen-arrive max-w-[92%] self-start rounded-[11px] rounded-bl-[3px] border border-kitchen-hairline bg-kitchen-glass-2 px-4 py-3.5"
              >
                {bubble.lines.map((line) => (
                  <div
                    key={line.label}
                    className="flex justify-between gap-4 text-[0.82rem] text-kitchen-ink-2 not-first:mt-1"
                  >
                    <span>{line.label}</span>
                    <span className="tabular-nums">{line.amount}</span>
                  </div>
                ))}
                <div className="my-3 h-px bg-kitchen-hairline" />
                <div className="flex justify-between text-[0.86rem] font-medium">
                  <span>{bubble.total.label}</span>
                  <span className="tabular-nums">{bubble.total.amount}</span>
                </div>
                <p className="mt-2 text-[0.72rem] tracking-wide text-kitchen-ink-3">
                  {bubble.note}
                </p>
              </div>
            ) : (
              <div
                key={index}
                className={
                  bubble.kind === "guest"
                    ? "kitchen-arrive max-w-[83%] self-end rounded-[11px] rounded-br-[3px] bg-kitchen-ink px-3.5 py-2.5 text-[0.855rem] leading-relaxed font-light text-kitchen-paper"
                    : "kitchen-arrive max-w-[83%] self-start rounded-[11px] rounded-bl-[3px] border border-kitchen-hairline bg-kitchen-glass-2 px-3.5 py-2.5 text-[0.855rem] leading-relaxed font-light text-kitchen-ink-2"
                }
              >
                {bubble.text}
              </div>
            ),
          )}

          {typing ? (
            <div
              className="flex w-fit gap-1 self-start rounded-[11px] rounded-bl-[3px] border border-kitchen-hairline bg-kitchen-glass-2 px-3.5 py-3"
              aria-hidden="true"
            >
              <i className="kitchen-tap size-1 rounded-full bg-kitchen-ink-3" />
              <i className="kitchen-tap size-1 rounded-full bg-kitchen-ink-3 [animation-delay:160ms]" />
              <i className="kitchen-tap size-1 rounded-full bg-kitchen-ink-3 [animation-delay:320ms]" />
            </div>
          ) : null}
        </div>
      </div>

      <p className="mx-auto mt-[1.15rem] max-w-[27rem] text-center text-[0.75rem] leading-relaxed text-kitchen-ink-3">
        The restaurant&rsquo;s own WhatsApp number. No app to install — not for
        the kitchen, not for the guest.
      </p>
    </div>
  );
}
