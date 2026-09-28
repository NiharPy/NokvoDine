/**
 * How long an order has been waiting, and whether that is yet a problem.
 *
 * The board showed `timeAgo(created_at)` in grey beside the diner's name, at
 * the same weight as everything else on the card. So the one number that
 * decides which order to touch next was the hardest number on the screen to
 * find — and the board said nothing at all about the thing the server was
 * about to do:
 *
 * ⚠️ **AN UNACCEPTED ORDER IS CANCELLED BY THE SERVER, NOT BY A PERSON.**
 * `backend/app/orders/sla.py` sweeps anything still at `new` past
 * `acceptance_sla_minutes`, and warns the diner at half of it. A kitchen
 * watching the board had no way to see that money was about to evaporate, and
 * nothing to tell it apart from an order that arrived a moment ago.
 *
 * ⚠️ **EVERY THRESHOLD HERE IS A FACT ABOUT THE SERVER, NOT A DESIGNER'S
 * OPINION.** `warm` is the minute the diner is told the order is running late.
 * `late` is the approach to the minute it is swept. Both are read from the
 * restaurant's own row rather than assumed, because `sla.py` says why: "One
 * global constant would impose a service level on kitchens that never agreed to
 * it." A countdown drawn from a guessed twenty minutes is a false factual claim
 * on screen for every kitchen set to anything else.
 *
 * ⚠️ **AND NOTHING PAST `new` GETS A COUNTDOWN, BECAUSE NOTHING SWEEPS IT.**
 * `sla.py` is explicit: orders stuck in `preparing` "are FLAGGED AND NEVER
 * TOUCHED. The kitchen has committed; only a human can decide what happened to
 * real food." A cooking order therefore gets an age measured against the
 * kitchen's own promise — `prep_time_minutes` — and no threat, because there
 * is none to make.
 */

import type { Order } from "@/lib/api";

/** The two numbers from `GET /api/delivery`, or null when it could not be read. */
export type Timings = {
  prep_time_minutes: number;
  acceptance_sla_minutes: number;
};

export type Tone = "calm" | "warm" | "late";

export type Urgency = {
  tone: Tone;
  /** The age itself, always shown: "4m", "2h 10m". */
  label: string;
  /** What the age MEANS, when it means something. Undefined is the common case
   *  and renders nothing — a card with no note is a card with no problem. */
  note?: string;
};

export function ageMinutes(iso: string, now = Date.now()): number {
  return Math.max(0, Math.floor((now - new Date(iso).getTime()) / 60_000));
}

/** "4m" / "1h 20m". Compact because it sits in a pill beside the order code. */
export function elapsed(minutes: number): string {
  if (minutes < 60) return `${minutes}m`;
  const hours = Math.floor(minutes / 60);
  const rest = minutes % 60;
  return rest ? `${hours}h ${rest}m` : `${hours}h`;
}

/**
 * ⚠️ MEASURED FROM `created_at`, WHICH IS THE DINER'S WAIT AND NOT THE
 * KITCHEN'S. There are no per-stage timestamps on `OrderOut` to measure from —
 * `accepted_at` exists on the row and is not served — so "time in this stage"
 * is not computable and is not claimed. The diner's wait is also the number the
 * sweeper acts on and the number a complaint will be about, so it is the right
 * one to show even where both are available.
 */
export function urgency(
  order: Order,
  timings: Timings | null,
  now = Date.now(),
): Urgency {
  const minutes = ageMinutes(order.created_at, now);
  const label = elapsed(minutes);

  // ⚠️ FAIL TOWARD SAYING LESS. With no timings read, the age is still true and
  // every threshold would be invented — so the clock keeps its number and drops
  // every claim about it.
  if (timings === null) return { tone: "calm", label };

  if (order.status === "new") {
    const sla = timings.acceptance_sla_minutes;
    const remaining = sla - minutes;

    // Past the sweep. The poll is five seconds wide and the sweeper's tick is
    // not, so this state is real and briefly visible — and "cancels in -2m" is
    // not a sentence.
    if (remaining <= 0) {
      return { tone: "late", label, note: "past the accept deadline" };
    }
    // The last quarter, or the last five minutes, whichever is longer: a
    // 20-minute SLA warns at 5 left, a 60-minute one at 15.
    if (remaining <= Math.max(5, Math.round(sla / 4))) {
      return { tone: "late", label, note: `cancels in ${remaining}m` };
    }
    // Half-time. ⚠️ THE DINER HAS JUST BEEN TOLD, so the kitchen should know
    // that they know — `sla.py` sends its warning at exactly this point.
    if (minutes >= sla / 2) {
      return { tone: "warm", label, note: "diner told it is late" };
    }
    return { tone: "calm", label };
  }

  // Cooking or waiting to be picked up. Nothing will sweep these, so the only
  // honest reference is what the kitchen itself promised.
  const prep = timings.prep_time_minutes;
  if (prep <= 0) return { tone: "calm", label };

  // ⚠️ **NO PREP-TIME SENTENCE ONCE IT HAS LEFT THE BUILDING.** An order out
  // for delivery is not late because the KITCHEN is slow — the food was made
  // and handed over — and "past your prep time" on a rider's journey blames
  // the wrong half of it. The age still escalates, because the diner is still
  // waiting and that is real; what it does not do is say a thing we cannot
  // know. There is no delivery ETA on `OrderOut` to measure against.
  const blameable = order.status === "preparing" || order.status === "ready";

  if (minutes >= prep * 2) {
    return {
      tone: "late",
      label,
      note: blameable ? `${elapsed(minutes - prep)} over` : undefined,
    };
  }
  if (minutes >= prep) {
    return {
      tone: "warm",
      label,
      note: blameable ? "past your prep time" : undefined,
    };
  }
  return { tone: "calm", label };
}

/**
 * The pill, and the column header's dot, share these so a board reads as one
 * scale. Written out per tone rather than composed, because Tailwind v4 scans
 * source for literal class names and a built string is a class that never ships.
 */
export const TONE_PILL: Record<Tone, string> = {
  calm: "border-black/10 bg-black/[0.04] text-neutral-600 dark:border-white/10 dark:bg-white/[0.06] dark:text-neutral-400",
  warm: "border-amber-500/40 bg-amber-500/10 text-amber-700 dark:text-amber-300",
  late: "border-red-500/40 bg-red-500/10 text-red-700 dark:text-red-300",
};

/** The card's left edge. Carries the URGENCY, not the status: a new order that
 *  just landed is unremarkable and a cooking order half an hour late is not, and
 *  colouring by stage would say the opposite of both. */
export const TONE_EDGE: Record<Tone, string> = {
  calm: "border-l-black/10 dark:border-l-white/10",
  warm: "border-l-amber-500",
  late: "border-l-red-500",
};

export const TONE_DOT: Record<Tone, string> = {
  calm: "bg-neutral-400 dark:bg-neutral-600",
  warm: "bg-amber-500",
  late: "bg-red-500",
};

/**
 * The worst tone in a column, for its header. "Where is the work" is answerable
 * from the phone switcher's counts; this is the same question on a desktop
 * board, where five counts are visible at once and none of them says which one
 * is on fire.
 */
export function worstTone(
  orders: Order[],
  timings: Timings | null,
  now = Date.now(),
): Tone {
  let worst: Tone = "calm";
  for (const order of orders) {
    const { tone } = urgency(order, timings, now);
    if (tone === "late") return "late";
    if (tone === "warm") worst = "warm";
  }
  return worst;
}
