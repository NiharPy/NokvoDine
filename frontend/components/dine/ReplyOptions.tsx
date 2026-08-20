"use client";

import type { OptionsData } from "@/lib/dine/transport";

/**
 * The tappable answers under a question — the web half of what `agent.py`
 * does with WhatsApp reply buttons.
 *
 * ONE HONEST DIFFERENCE FROM WHATSAPP. `app/api/diner.py` records that "a
 * tapped button is not natural language": WhatsApp buttons carry ids
 * (`act:cart`, `confirm:yes`) that resolve to an action, skipping the router
 * and the referent resolver entirely. The general discovery bot has no action
 * layer — every turn is prose from a model — so these are SUGGESTED REPLIES.
 * Tapping one sends that text as the diner's own message, through the same
 * path typing it would take. They save typing; they do not resolve anything,
 * and nothing downstream should be written as though they do.
 *
 * Three or fewer render as buttons and more as a list, which is the same
 * choice `agent.py` makes between `send_buttons` and `send_list`. The backend
 * has already applied WhatsApp's length caps (app/chat/options.py).
 */
export function ReplyOptions({
  data,
  onPick,
}: {
  data: OptionsData;
  onPick: (text: string) => void;
}) {
  const options = data.options ?? [];
  if (options.length === 0) return null;

  // Stacked and full-width past three, because a wrapping row of eight pills
  // is a shape the eye has to solve before it can read any of them.
  const stacked = data.style === "list";

  return (
    <div
      className={
        stacked ? "mt-3 flex flex-col gap-1.5" : "mt-3 flex flex-wrap gap-2"
      }
    >
      {options.map((option) => (
        <button
          key={option}
          type="button"
          onClick={() => onPick(option)}
          className={
            stacked
              ? "dine-focus rounded-dine-card border border-dine-line bg-dine-surface px-3.5 py-2.5 text-left text-[14px] text-dine-ink-2 transition-colors hover:border-dine-brand/60 hover:text-dine-ink"
              : "dine-focus rounded-dine-pill border border-dine-brand/40 bg-dine-surface px-3.5 py-2 text-[13.5px] font-medium text-dine-ink-2 transition-all duration-200 hover:-translate-y-px hover:border-dine-brand hover:bg-dine-brand/10 hover:text-dine-ink active:translate-y-0"
          }
        >
          {option}
        </button>
      ))}
    </div>
  );
}
