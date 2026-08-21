"use client";

import { useEffect, useState } from "react";

import { AddressForm } from "@/components/dine/AddressForm";
import { BrandMark } from "@/components/dine/BrandMark";
import { CheckIcon, CopyIcon } from "@/components/dine/Icons";
import { PlaceResults } from "@/components/dine/PlaceResults";
import { ReplyOptions } from "@/components/dine/ReplyOptions";
import { RichText } from "@/components/dine/RichText";
import { ThinkingTrace, thinkingLabel } from "@/components/dine/ThinkingTrace";
import type { Coords, PlacesData } from "@/lib/dine/places";
import type {
  OptionsData,
  RoutingData,
  ServedData,
} from "@/lib/dine/transport";

/**
 * One turn in the thread.
 *
 * THE ASYMMETRY IS DELIBERATE. The diner's own words go in a bubble — short,
 * right-aligned, saffron, unmistakably theirs. The answer does not: it is set
 * as prose against the panel, with the mark beside it, because an answer that
 * runs to three headings and eight bullets inside a rounded rectangle reads as
 * a toy, and the same content set as a document reads as a product. Two
 * bubbles facing each other is the look of a chat demo; this is the look of
 * something answering you.
 */
export function Message({
  role,
  text,
  routing,
  served,
  places,
  coords,
  onGrantCoords,
  options,
  addressRequested,
  onPickOption,
  streaming,
}: {
  role: "user" | "assistant";
  text: string;
  routing?: RoutingData;
  served?: ServedData;
  places?: PlacesData;
  coords?: Coords;
  onGrantCoords?: (coords: Coords) => void;
  options?: OptionsData;
  addressRequested?: boolean;
  onPickOption?: (text: string) => void;
  streaming?: boolean;
}) {
  if (role === "user") {
    return (
      <div className="dine-rise flex justify-end">
        <div className="dine-brand-gradient max-w-[84%] rounded-[20px] rounded-br-[8px] px-4 py-2.5 text-[15.5px] leading-relaxed whitespace-pre-wrap text-dine-brand-ink shadow-[var(--dine-shadow-brand)] sm:max-w-[76%]">
          {text}
        </div>
      </div>
    );
  }

  return (
    <div className="dine-rise group flex gap-3 sm:gap-3.5">
      <BrandMark size={22} className="mt-1" />
      <div className="min-w-0 flex-1">
        {routing && (
          <ThinkingTrace data={routing} served={served} className="mb-2" />
        )}
        <div className="dine-prose">
          <RichText text={text} />
          {streaming && <span className="dine-caret" aria-hidden="true" />}
        </div>
        {/* The cards come after the prose and before everything else — the
            answer's commentary, then the answer.

            Rendered WHILE STREAMING, unlike the options below, because they
            arrive seconds before the first token and reading them early is the
            whole point. A card resolves nothing; an option sends a message,
            which is why that one waits. */}
        {places && onPickOption && onGrantCoords && (
          <PlaceResults
            data={places}
            coords={coords}
            onGrant={onGrantCoords}
            onAsk={onPickOption}
          />
        )}
        {/* Options before the copy control: one is the thing to do next, the
            other is a utility that only appears on hover. */}
        {!streaming && addressRequested && onPickOption && (
          <AddressForm onSubmit={onPickOption} />
        )}
        {!streaming && !addressRequested && options && onPickOption && (
          <ReplyOptions data={options} onPick={onPickOption} />
        )}
        {!streaming && text.trim() !== "" && <CopyButton text={text} />}
      </div>
    </div>
  );
}

/**
 * Hidden until hover on a pointer device, always present on touch — there is
 * no hover to reveal it with on a phone, and a control you cannot discover is
 * the same as one that is not there.
 */
function CopyButton({ text }: { text: string }) {
  const [copied, setCopied] = useState(false);

  useEffect(() => {
    if (!copied) return;
    const timer = setTimeout(() => setCopied(false), 1600);
    return () => clearTimeout(timer);
  }, [copied]);

  return (
    <button
      type="button"
      onClick={() => {
        void navigator.clipboard
          .writeText(text)
          .then(() => setCopied(true))
          .catch(() => undefined);
      }}
      aria-label={copied ? "Copied" : "Copy this answer"}
      className="dine-focus mt-2.5 -ml-1 inline-flex items-center gap-1.5 rounded-dine-pill px-2 py-1 text-[11.5px] text-dine-ink-3 transition-all duration-200 hover:bg-dine-surface-2 hover:text-dine-ink-2 sm:opacity-0 sm:group-hover:opacity-100 sm:focus-visible:opacity-100"
    >
      {copied ? (
        <CheckIcon className="size-3.5 text-dine-veg" />
      ) : (
        <CopyIcon className="size-3.5" />
      )}
      {copied ? "Copied" : "Copy"}
    </button>
  );
}

/**
 * What fills the ~3 seconds the router takes before a single token exists.
 *
 * Three skeleton lines rather than a bouncing ellipsis, because the shape of
 * what is coming is itself information, and because the ellipsis was the only
 * thing on screen for the whole wait. The label sharpens the moment routing
 * lands: "Thinking" for the first second or so, then the actual kind of work —
 * "Picking dishes", "Searching restaurants" — which the router has already
 * decided and the backend already sent.
 */
export function Thinking({ routing }: { routing?: RoutingData }) {
  return (
    <div className="dine-rise flex gap-3 sm:gap-3.5" aria-live="polite">
      <BrandMark size={22} className="mt-1" />
      <div className="min-w-0 flex-1 pt-0.5">
        <div className="flex items-center gap-1.5 text-[12px] font-medium text-dine-ink-2">
          {thinkingLabel(routing)}
          <span className="inline-flex items-center gap-[3px] pb-[1px]">
            {[0, 1, 2].map((i) => (
              <span
                key={i}
                className="dine-dot size-[3px] rounded-full bg-dine-ink-3"
                style={{ animationDelay: `${i * 160}ms` }}
              />
            ))}
          </span>
        </div>
        <div className="mt-3 flex flex-col gap-2">
          {[68, 92, 47].map((width, i) => (
            <div
              key={width}
              className="dine-skeleton h-[9px]"
              style={{ width: `${width}%`, animationDelay: `${i * 180}ms` }}
            />
          ))}
        </div>
      </div>
    </div>
  );
}
