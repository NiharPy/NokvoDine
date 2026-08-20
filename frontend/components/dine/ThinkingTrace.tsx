"use client";

import type { RoutingData, ServedData } from "@/lib/dine/transport";

/**
 * The one line of provenance above each answer: what the router decided, which
 * model answered, how long the decision took.
 *
 * The backend emits this as its FIRST data event, deliberately, so the client
 * can render something the instant routing finishes rather than waiting on the
 * first token. Routing is ~2.5–3.5s of the wait on a live call, so this is most
 * of the perceived-speed win, and the data costs nothing extra — it was being
 * computed and thrown away.
 *
 * It also makes the system legible: a diner watching "biryani →
 * dish_recommendation" appear before the words do can see that it understood.
 *
 * Presented as one quiet line rather than a row of chips. The earlier version
 * showed intent, model, a raw confidence percentage and `3455.46 ms` as four
 * separate pills, which gave debug output the visual weight of content. This
 * says the same things at the weight they deserve, and rounds the numbers a
 * human way.
 */
export function ThinkingTrace({
  data,
  served,
  className = "",
}: {
  data: RoutingData;
  served?: ServedData;
  className?: string;
}) {
  const { intent, model, confidence, latency_ms: latency } = data;
  if (!intent && !model) return null;

  return (
    <div
      className={`flex flex-wrap items-center gap-x-2 gap-y-1 text-[11.5px] text-dine-ink-3 ${className}`}
    >
      {intent && (
        <span className="font-medium text-dine-ink-2">{intentLabel(intent)}</span>
      )}
      {model && (
        <>
          <Dot />
          <span className="font-mono text-[10.5px] tracking-tight">
            {model}
            {/* `data-served` is the backend's last event and says which
                deployment actually answered. It differs from the decision only
                when a 429 forced a fallback — which is precisely the case
                worth seeing, and it was being thrown away. */}
            {served?.fell_back && served.served_by && (
              <span className="text-dine-brand-dim"> → {served.served_by}</span>
            )}
          </span>
        </>
      )}
      {typeof confidence === "number" && (
        <>
          <Dot />
          <ConfidenceMeter value={confidence} />
        </>
      )}
      {typeof latency === "number" && (
        <>
          <Dot />
          <span className="tabular-nums">{formatLatency(latency)}</span>
        </>
      )}
    </div>
  );
}

function Dot() {
  return <span className="text-dine-ink-3/45">·</span>;
}

/**
 * Three bars rather than "45%".
 *
 * A percentage invites a diner to read a number they have no scale for; three
 * bars read as "fairly sure" at a glance and stay honest, because the exact
 * figure is still in the title attribute for anyone debugging the router.
 */
function ConfidenceMeter({ value }: { value: number }) {
  const filled = value >= 0.8 ? 3 : value >= 0.55 ? 2 : 1;
  return (
    <span
      className="inline-flex items-end gap-[2px]"
      title={`router confidence ${Math.round(value * 100)}%`}
      aria-label={`Router confidence ${Math.round(value * 100)} percent`}
    >
      {[0, 1, 2].map((i) => (
        <span
          key={i}
          className={
            i < filled
              ? "w-[3px] rounded-[1px] bg-dine-brand"
              : "w-[3px] rounded-[1px] bg-dine-ink-3/30"
          }
          style={{ height: 4 + i * 2.5 }}
        />
      ))}
    </span>
  );
}

/** 840ms stays milliseconds; anything slower becomes "3.5s". */
function formatLatency(ms: number): string {
  return ms < 1000 ? `${Math.round(ms)}ms` : `${(ms / 1000).toFixed(1)}s`;
}

/**
 * `complex_multi_constraint_search` → "Complex multi constraint search".
 *
 * The taxonomy in `backend/app/router/taxonomy.py` has 37 intents and grows;
 * deriving the label from the name means a new intent is readable here the day
 * it ships, with no table to forget to update. The three prefixes that only
 * describe the tier — and read as jargon to a diner — are dropped.
 */
export function intentLabel(intent: string): string {
  const words = intent
    .replace(/^(complex|simple|general)_/, "")
    .replace(/_/g, " ")
    .trim();
  return words.charAt(0).toUpperCase() + words.slice(1);
}

/**
 * What to say while the answer is still being written.
 *
 * Before routing lands there is nothing true to say but "Thinking". After it
 * lands there is: the router has already named the kind of question this is,
 * so the label can describe the actual work rather than animate a placeholder.
 */
export function thinkingLabel(data: RoutingData | undefined): string {
  if (!data?.intent) return "Thinking";
  const intent = data.intent;
  if (intent.includes("recommendation")) return "Picking dishes";
  if (intent.includes("discovery")) return "Searching restaurants";
  if (intent.includes("search")) return "Narrowing the options";
  if (intent.includes("comparison")) return "Comparing";
  if (intent.includes("order")) return "Checking your orders";
  if (intent.includes("cart")) return "Updating your cart";
  if (intent.includes("planning") || intent.includes("reasoning")) {
    return "Working it out";
  }
  if (intent === "greeting") return "Saying hello";
  return "Looking it up";
}
