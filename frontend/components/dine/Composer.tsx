"use client";

import { useEffect, useRef, useState } from "react";

import { ArrowUpIcon, StopIcon } from "@/components/dine/Icons";
import { SearchPanel, flatten, type Row } from "@/components/dine/SearchResults";
import { useDiscoverySearch, whatsappHandoff } from "@/lib/dine/search";

/** `ChatMessage.content` in backend/app/chat/api.py caps at 4000 characters. */
const MAX_CHARS = 4000;
const MAX_ROWS_PX = 168;

/**
 * The composer.
 *
 * A textarea, not an input, and that is the whole point of the component. A
 * diner describing what they want ("something light, no mushroom, two people,
 * under ₹500") writes more than one line, and a single-line input hides
 * everything but the tail of it while they type.
 *
 * FOUR THINGS THAT ARE EASY TO GET WRONG AND ARE HANDLED HERE.
 *
 * 1. ENTER SENDS, SHIFT+ENTER BREAKS — but not while an IME is composing.
 *    Telugu, Hindi and Japanese input all commit a candidate with Enter, so a
 *    naive keydown handler sends half a word the moment someone types in their
 *    own script. `isComposing` is the guard, and this surface answers in the
 *    diner's own script by design (backend/app/chat/language.py), so it is not
 *    a hypothetical.
 *
 * 2. THE FONT IS 16px. Anything smaller and iOS zooms the whole page in when
 *    the field is focused, which no amount of viewport tuning undoes.
 *
 * 3. THE HEIGHT IS RESET BEFORE IT IS MEASURED. Without the reset, `scrollHeight`
 *    only ever reports the tallest the box has been, so it grows and never
 *    shrinks.
 *
 * 4. STOP REPLACES SEND WHILE STREAMING, in the same place, rather than
 *    appearing beside it. A running answer the diner cannot interrupt is the
 *    single most frustrating state a chat UI has.
 *
 * IT IS ALSO A SEARCH BOX. Typing queries `/api/discovery/search` and opens a
 * panel of real restaurants and dishes above the field. The two behaviours
 * share one input on purpose: a diner who knows what they want types the dish
 * and gets taken to the kitchen, and a diner who does not describe a craving
 * and presses Enter. Nothing asks them to choose a mode first.
 *
 * Picking a result HANDS OFF to that restaurant's own WhatsApp, which is what
 * `Restaurant.whatsapp_phone` exists for — discovery finds the kitchen, the
 * kitchen's own agent takes the order. Enter still sends the typed message
 * whenever nothing in the panel is highlighted, so the chat is never captured
 * by the search.
 */
export function Composer({
  value,
  onChange,
  onSubmit,
  onStop,
  busy,
  autoFocus = false,
  onFocus,
  placeholder = "Something light, not too spicy, under ₹300…",
}: {
  value: string;
  onChange: (value: string) => void;
  onSubmit: (text: string) => void;
  onStop: () => void;
  busy: boolean;
  autoFocus?: boolean;
  onFocus?: () => void;
  placeholder?: string;
}) {
  const field = useRef<HTMLTextAreaElement | null>(null);
  const [composing, setComposing] = useState(false);
  const [dismissed, setDismissed] = useState(false);
  const [active, setActive] = useState(-1);

  // Nothing is searched while an answer is streaming: the panel would cover
  // the words arriving, and the diner is reading, not looking.
  const results = useDiscoverySearch(busy ? "" : value);
  const rows = flatten(results);
  const open = !dismissed && !busy && rows.length > 0;

  useEffect(() => {
    const el = field.current;
    if (!el) return;
    const resize = () => {
      el.style.height = "auto";
      el.style.height = `${Math.min(Math.max(el.scrollHeight, 40), MAX_ROWS_PX)}px`;
    };
    // Measure after layout, and remeasure as the floating dock expands or a
    // phone changes width or orientation.
    const frame = requestAnimationFrame(resize);
    let width = el.getBoundingClientRect().width;
    const observer = new ResizeObserver(([entry]) => {
      if (!entry || entry.contentRect.width === width) return;
      width = entry.contentRect.width;
      resize();
    });
    observer.observe(el);
    return () => {
      cancelAnimationFrame(frame);
      observer.disconnect();
    };
  }, [value]);

  // A new query invalidates the old highlight. Without this, ↓↓ then typing
  // one more letter leaves the third row of a different result set selected,
  // and Enter opens a restaurant the diner never looked at.
  //
  // Adjusted DURING RENDER rather than in an effect. React documents this
  // exact shape for "reset state when something changes": setting state while
  // rendering re-runs this component before anything is committed, so the
  // stale highlight is never painted. In an effect it would be — one frame
  // with the wrong row lit, then a second render to fix it.
  const [queried, setQueried] = useState(value);
  if (queried !== value) {
    setQueried(value);
    setActive(-1);
    setDismissed(false);
  }

  function pick(row: Row) {
    const phone =
      row.kind === "restaurant"
        ? row.hit.whatsapp_phone
        : row.hit.restaurant_whatsapp_phone;

    if (phone) {
      // Pre-filled, NOT sent. `wa.me` opens the conversation with the text in
      // the box and the diner presses send on a message they have read —
      // nothing leaves on their behalf from a keypress in a search box.
      const text =
        row.kind === "dish"
          ? `Hi! I'd like to order the ${row.hit.name}. (Found you on NOKVO Dine.)`
          : `Hi! I found ${row.hit.name} on NOKVO Dine.`;
      window.open(
        whatsappHandoff(phone, text),
        "_blank",
        "noopener,noreferrer",
      );
      onChange("");
      return;
    }

    // A restaurant with no WhatsApp configured yet — `whatsapp_phone` is
    // nullable so existing rows keep working. Asking the assistant is a worse
    // answer than the handoff, but it is never a dead click.
    const question =
      row.kind === "dish"
        ? `Tell me about the ${row.hit.name} at ${row.hit.restaurant_name}.`
        : `Tell me about ${row.hit.name}.`;
    onSubmit(question);
    onChange("");
  }

  const canSend = value.trim().length > 0 && !busy;
  const remaining = MAX_CHARS - value.length;

  return (
    <div className="relative px-3 pt-2 sm:px-5">
      {open && (
        <SearchPanel
          results={results}
          rows={rows}
          active={active}
          onHover={setActive}
          onPick={pick}
        />
      )}

      <form
        onSubmit={(event) => {
          event.preventDefault();
          if (canSend) onSubmit(value);
        }}
        className="dine-composer flex items-end gap-2 py-2 pr-2 pl-3.5 sm:pl-4"
      >
        <textarea
          ref={field}
          rows={1}
          value={value}
          autoFocus={autoFocus}
          maxLength={MAX_CHARS}
          onChange={(event) => onChange(event.target.value)}
          onCompositionStart={() => setComposing(true)}
          onCompositionEnd={() => setComposing(false)}
          onFocus={() => {
            setDismissed(false);
            onFocus?.();
          }}
          onBlur={() => setDismissed(true)}
          onKeyDown={(event) => {
            // An IME owns every key while it is composing — arrows move
            // through candidates and Enter commits one. Intercepting any of
            // them here would break typing in Telugu or Hindi, which is a
            // first-class case on this surface, not an edge one.
            if (composing || event.nativeEvent.isComposing) return;

            if (open && (event.key === "ArrowDown" || event.key === "ArrowUp")) {
              event.preventDefault();
              const step = event.key === "ArrowDown" ? 1 : -1;
              // Wraps, and -1 (nothing highlighted) is a real position in the
              // cycle: ↑ from the first row returns to the typed text, so
              // Enter sends it rather than opening whatever was last hovered.
              setActive((current) => {
                const next = current + step;
                if (next < -1) return rows.length - 1;
                if (next >= rows.length) return -1;
                return next;
              });
              return;
            }

            if (event.key === "Escape" && open) {
              event.preventDefault();
              setDismissed(true);
              return;
            }

            if (event.key !== "Enter" || event.shiftKey) return;
            event.preventDefault();
            if (open && active >= 0) {
              pick(rows[active]);
              return;
            }
            if (canSend) onSubmit(value);
          }}
          placeholder={placeholder}
          aria-label="Tell NOKVO Dine what you feel like eating, or search for a restaurant or dish"
          role="combobox"
          aria-expanded={open}
          aria-controls="dine-search-results"
          aria-autocomplete="list"
          className="dine-scroll max-h-[168px] min-w-0 flex-1 resize-none self-center bg-transparent py-2 text-[16px] leading-6 text-dine-ink outline-none placeholder:text-dine-ink-3"
        />

        {remaining < 400 && (
          <span
            className={`self-center pr-1 text-[11px] tabular-nums ${
              remaining < 60 ? "text-dine-nonveg" : "text-dine-ink-3"
            }`}
          >
            {remaining}
          </span>
        )}

        <button
          type={busy ? "button" : "submit"}
          onClick={busy ? onStop : undefined}
          disabled={!busy && !canSend}
          aria-label={busy ? "Stop generating" : "Send"}
          className={`dine-focus grid size-10 shrink-0 place-items-center rounded-full transition-all duration-200 ${
            busy
              ? "bg-dine-surface-2 text-dine-ink-2 hover:text-dine-ink"
              : canSend
                ? "dine-brand-gradient text-dine-brand-ink shadow-[var(--dine-shadow-brand)] hover:brightness-105 active:scale-95"
                : "bg-dine-surface-2 text-dine-ink-3"
          }`}
        >
          {busy ? <StopIcon className="size-4" /> : <ArrowUpIcon className="size-5" />}
        </button>
      </form>

      {/* Desktop only: on a phone there is no Shift key to tell anyone about,
          and the hint would just eat a line above the keyboard. */}
      <p className="hidden px-1.5 pt-2 text-center text-[11px] text-dine-ink-3 sm:block">
        <kbd className="font-sans font-medium">Enter</kbd> to send ·{" "}
        <kbd className="font-sans font-medium">Shift</kbd>+
        <kbd className="font-sans font-medium">Enter</kbd> for a new line
      </p>
    </div>
  );
}
