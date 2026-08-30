/**
 * The WhatsApp connection status vocabulary, shared by both consoles.
 *
 * Extracted from `app/(console)/whatsapp/page.tsx` when the staff console grew
 * a restaurant list that shows the same statuses. One vocabulary, not two that
 * drift — the day "suspended" starts rendering amber on one screen and red on
 * the other is the day nobody trusts either.
 *
 * WHAT DELIBERATELY STAYED BEHIND. The merchant page's `blurb` strings are
 * written in the second person — "Your number is connected", "Meta is reviewing
 * your business details" — because they are addressed to the restaurant owner
 * reading their own connection. A rep scanning three hundred rows is not the
 * audience for "your", so the label and the tone travel here and the sentences
 * do not.
 */

import type { ConnectionStatus } from "@/lib/api";

export type Tone = "idle" | "busy" | "good" | "bad";

export const TONE_CLASS: Record<Tone, string> = {
  idle: "bg-neutral-500/10 text-neutral-600 dark:text-neutral-300",
  busy: "bg-amber-500/10 text-amber-700 dark:text-amber-300",
  good: "bg-emerald-500/10 text-emerald-700 dark:text-emerald-300",
  bad: "bg-red-500/10 text-red-700 dark:text-red-300",
};

export const STATUS_LABEL: Record<ConnectionStatus, { label: string; tone: Tone }> = {
  not_connected: { label: "Not connected", tone: "idle" },
  pending: { label: "Getting ready", tone: "busy" },
  link_sent: { label: "Waiting for you", tone: "busy" },
  awaiting_meta: { label: "Waiting on Meta", tone: "busy" },
  live: { label: "Live", tone: "good" },
  // Coexistence: the owner changed phone or reinstalled the WhatsApp Business
  // app, so Meta detached the Cloud API companion and is reattaching it. Busy
  // rather than bad — nobody has to do anything, and it usually clears in
  // minutes. Calling it "Suspended" would send a rep to a restaurant that is
  // fine.
  reconnecting: { label: "Reconnecting", tone: "busy" },
  suspended: { label: "Suspended", tone: "bad" },
  migrating: { label: "Moving providers", tone: "busy" },
  retired: { label: "Disconnected", tone: "idle" },
};

/** The status of a restaurant that has no connection row at all. */
export const NO_CONNECTION: ConnectionStatus = "not_connected";
