"use client";

import { useEffect, useState } from "react";

import Palette from "@/components/charts/Palette";
import { ApiError, ultraVoice, type VoiceUsage } from "@/lib/api";

/**
 * Voice note ordering: how many arrived, how they ended, and what the audio
 * cost.
 *
 * ⚠️ IT COUNTS ROWS, NOT TRANSCRIPTS. `inbound_messages` keeps its metadata
 * after the payload is erased — a message type, a duration, two timestamps —
 * which is the only reason this page can exist. Nothing behind it has ever held
 * what a diner said, and nothing here should ever show it.
 *
 * ⚠️ THREE NUMBERS THAT ARE NOT DERIVABLE FROM EACH OTHER. `received` counts
 * what arrived, `transcribed` and `refused` count how they ENDED, and a note
 * still in flight is neither. A tab that showed only a total would be silent
 * about the one state an operator can act on.
 *
 * ⚠️ THE QUEUE PANEL IS WIDER THAN THIS TAB, DELIBERATELY. Voice is what
 * required `INBOUND_QUEUE_ENABLED`, so voice is what put EVERY inbound message
 * on the durable table. `needs_review` had no surface anywhere in the product
 * before this — README §99 records 105 messages ignored in 24 hours with
 * nothing telling the diner and nothing alerting anyone, which is the failure
 * this panel exists to make impossible to miss.
 */

const RANGES = [7, 30, 90] as const;

const W = 720;
const H = 170;
const PAD = { top: 12, right: 12, bottom: 26, left: 40 };

/** Deepgram's refusal reasons, in the operator's language rather than ours. */
const REASON: Record<string, string> = {
  unclear_audio: "Too unclear to transcribe confidently",
  too_long: "Longer than the cap",
  too_large: "Bigger than the byte cap",
  invalid_audio: "Not audio we could read",
  not_enabled: "Voice was switched off for this restaurant",
  not_configured: "No Deepgram key on this deployment",
  provider_unavailable: "Deepgram was unreachable or erroring",
  provider_mismatch: "The account's provider did not match the message",
  provider_not_enabled: "The provider's media download is switched off",
  invalid_media_id: "The provider sent a media id we would not fetch",
  untrusted_media_url: "The media URL was not on Meta's CDN",
  invalid_provider_response: "Deepgram answered in a shape we do not accept",
  transcript_too_long: "Transcript past the length we will act on",
  processing_error: "The pipeline itself failed after transcription",
};

function human(seconds: number | null): string {
  if (seconds === null) return "—";
  if (seconds < 90) return `${Math.round(seconds)}s`;
  if (seconds < 5400) return `${Math.round(seconds / 60)}m`;
  return `${Math.round(seconds / 3600)}h`;
}

export default function VoiceTracker() {
  const [days, setDays] = useState<number>(30);
  const [data, setData] = useState<VoiceUsage | null>(null);
  const [error, setError] = useState<string | null>(null);

  // Nothing set synchronously in here — same reasoning as `MessageTracker`: a
  // slow range switch keeps the previous range on screen rather than blanking.
  useEffect(() => {
    let live = true;
    ultraVoice(days)
      .then((body) => {
        if (!live) return;
        setData(body);
        setError(null);
      })
      .catch((err) => {
        if (!live) return;
        setData(null);
        setError(err instanceof ApiError ? err.message : "Could not load voice usage.");
      });
    return () => {
      live = false;
    };
  }, [days]);

  return (
    <div className="space-y-6">
      {error && <p className="text-sm text-red-600 dark:text-red-400">{error}</p>}

      <div className="flex flex-wrap items-center gap-2">
        {RANGES.map((r) => (
          <button
            key={r}
            onClick={() => setDays(r)}
            className={`rounded-full border px-3 py-1 text-sm transition ${
              days === r
                ? "border-neutral-900 bg-neutral-900 text-white dark:border-white dark:bg-white dark:text-neutral-900"
                : "border-black/15 text-neutral-600 hover:border-black/30 dark:border-white/15 dark:text-neutral-400 dark:hover:border-white/30"
            }`}
          >
            Last {r} days
          </button>
        ))}
        {data && (
          <p className="ml-auto text-sm text-neutral-500">
            <span className="font-medium tabular-nums text-neutral-900 dark:text-neutral-100">
              {data.audio_minutes.toLocaleString()}
            </span>{" "}
            minutes of audio transcribed
          </p>
        )}
      </div>

      <Palette />
      {data && <Switches data={data} />}
      {data && <Queue data={data} />}
      {data && <Tiles data={data} />}
      {data && <Daily data={data} />}
      {data && data.reasons.length > 0 && <Reasons data={data} />}

      {!data && !error && <p className="text-sm text-neutral-500">Loading…</p>}
    </div>
  );
}

/**
 * Whether the feature is even on.
 *
 * ⚠️ ZERO HAS TWO MEANINGS AND THIS IS WHAT TELLS THEM APART. "No voice notes
 * this week" reads as a quiet week or as a broken feature depending entirely on
 * these two switches, and an operator should never have to go and read an env
 * file to find out which.
 */
function Switches({ data }: { data: VoiceUsage }) {
  if (data.enabled && data.configured) return null;
  return (
    <p className="rounded-lg border border-amber-500/30 bg-amber-500/5 px-3 py-2 text-sm text-neutral-700 dark:text-neutral-300">
      <strong className="font-medium">
        {!data.configured
          ? "No Deepgram key on this deployment."
          : "Voice ordering is switched off."}
      </strong>{" "}
      {!data.configured
        ? "Every voice note is refused before anything is downloaded, so the numbers below are a record of what was turned away."
        : "Voice notes reach the queue and are refused with a message asking the diner to type instead."}
    </p>
  );
}

/**
 * The durable inbox's own health.
 *
 * ⚠️ `needs_review` IS NEVER WINDOWED. A row parked three weeks ago is still
 * parked and still nobody's; hiding it because the reader picked "last 7 days"
 * is how it stayed invisible.
 */
function Queue({ data }: { data: VoiceUsage }) {
  const { needs_review, pending, oldest_pending_seconds, median_lag_seconds } = data.queue;
  const parked = needs_review > 0;

  return (
    <div
      className={`rounded-xl border p-4 ${
        parked
          ? "border-red-500/40 bg-red-500/5"
          : "border-black/10 bg-white dark:border-white/10 dark:bg-neutral-900"
      }`}
    >
      <div className="flex flex-wrap items-baseline gap-x-6 gap-y-2">
        <p className="text-sm font-medium">Inbound queue</p>
        <p className="text-sm text-neutral-500">
          <span
            className={`font-medium tabular-nums ${
              parked ? "text-red-600 dark:text-red-400" : "text-neutral-900 dark:text-neutral-100"
            }`}
          >
            {needs_review.toLocaleString()}
          </span>{" "}
          needs review
        </p>
        <p className="text-sm text-neutral-500">
          <span className="font-medium tabular-nums text-neutral-900 dark:text-neutral-100">
            {pending.toLocaleString()}
          </span>{" "}
          waiting
          {oldest_pending_seconds !== null && ` · oldest ${human(oldest_pending_seconds)}`}
        </p>
        <p className="text-sm text-neutral-500">
          median lag{" "}
          <span className="font-medium tabular-nums text-neutral-900 dark:text-neutral-100">
            {human(median_lag_seconds)}
          </span>
        </p>
      </div>
      <p className="mt-2 text-xs leading-snug text-neutral-500">
        {parked ? (
          <>
            <strong className="font-medium text-red-600 dark:text-red-400">
              A parked row is a diner who was never answered.
            </strong>{" "}
            The worker could not tell whether the message mutated a cart, so it
            stopped rather than replay it. These need a human.
          </>
        ) : (
          <>
            Every inbound message, not only voice — turning voice on is what put
            them all on this queue. Lag is arrival to completion; the worker
            drains conversations one at a time, so a slow transcription is felt
            by everyone else in the queue behind it.
          </>
        )}
      </p>
    </div>
  );
}

/** ⚠️ Received, and then how it ENDED. In flight is neither outcome. */
function Tiles({ data }: { data: VoiceUsage }) {
  const tiles = [
    { label: "Voice notes", value: data.received, note: "arrived in this window" },
    {
      label: "Transcribed",
      value: data.transcribed,
      note: "went through the ordering pipeline",
    },
    { label: "Refused", value: data.refused, note: "answered, nothing added to a cart" },
    {
      label: "Audio minutes",
      value: data.audio_minutes,
      note: "what Deepgram is billed on",
    },
  ];

  return (
    <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
      {tiles.map((t) => (
        <div
          key={t.label}
          className="rounded-xl border border-black/10 bg-white p-4 dark:border-white/10 dark:bg-neutral-900"
        >
          <p className="text-sm font-medium">{t.label}</p>
          <p className="mt-2 text-2xl font-semibold tabular-nums">
            {t.value.toLocaleString()}
          </p>
          <p className="mt-1 text-xs leading-snug text-neutral-500">{t.note}</p>
        </div>
      ))}
      {data.in_flight > 0 && (
        <p className="text-xs text-neutral-500 sm:col-span-2 lg:col-span-4">
          {data.in_flight.toLocaleString()} still in flight — counted in “voice
          notes”, in neither outcome yet.
        </p>
      )}
    </div>
  );
}

/**
 * Transcribed against refused, per day.
 *
 * Two marks per day rather than a stack: the question here is the RATIO, and a
 * stack makes the smaller of two adjacent quantities hard to read — which is
 * precisely the number that matters when refusals start climbing.
 */
function Daily({ data }: { data: VoiceUsage }) {
  const days = data.daily;

  if (days.length === 0) {
    return (
      <p className="rounded-xl border border-dashed border-black/15 px-4 py-8 text-center text-sm text-neutral-500 dark:border-white/15">
        No voice notes in this window.
      </p>
    );
  }

  const max = Math.max(1, ...days.map((d) => d.transcribed + d.refused));
  const plotW = W - PAD.left - PAD.right;
  const plotH = H - PAD.top - PAD.bottom;
  const slot = plotW / days.length;
  const barW = Math.min(12, Math.max(3, (slot * 0.62) / 2));
  const y = (v: number) => PAD.top + (1 - v / max) * plotH;
  const ticks = [0, 0.5, 1].map((f) => Math.round(max * f));

  const label = (iso: string) =>
    new Date(iso).toLocaleDateString("en-IN", { day: "numeric", month: "short" });

  return (
    <figure className="rounded-xl border border-black/10 bg-white p-4 dark:border-white/10 dark:bg-neutral-900">
      <figcaption className="mb-2 flex flex-wrap items-center gap-4 text-sm">
        <span className="font-medium">Voice notes per day</span>
        <span className="flex items-center gap-1.5 text-neutral-500">
          <span aria-hidden className="size-2.5 rounded-sm viz-fill-0" />
          Transcribed
        </span>
        <span className="flex items-center gap-1.5 text-neutral-500">
          <span aria-hidden className="size-2.5 rounded-sm viz-fill-3" />
          Refused
        </span>
      </figcaption>

      <svg viewBox={`0 0 ${W} ${H}`} className="w-full" role="img"
           aria-label="Voice notes per day, transcribed against refused">
        {ticks.map((t) => (
          <g key={t}>
            <line
              x1={PAD.left} x2={W - PAD.right} y1={y(t)} y2={y(t)}
              className="stroke-black/10 dark:stroke-white/10"
            />
            <text
              x={PAD.left - 6} y={y(t) + 4} textAnchor="end"
              className="fill-neutral-500 text-[10px] tabular-nums"
            >
              {t}
            </text>
          </g>
        ))}

        {days.map((d, i) => {
          const left = PAD.left + i * slot + (slot - barW * 2 - 2) / 2;
          return (
            <g key={d.day}>
              <rect
                x={left} y={y(d.transcribed)} width={barW}
                height={Math.max(0, y(0) - y(d.transcribed))}
                className="viz-fill-0" rx="1"
              />
              <rect
                x={left + barW + 2} y={y(d.refused)} width={barW}
                height={Math.max(0, y(0) - y(d.refused))}
                className="viz-fill-3" rx="1"
              />
              {days.length <= 14 && (
                <text
                  x={left + barW} y={H - 8} textAnchor="middle"
                  className="fill-neutral-500 text-[10px]"
                >
                  {label(d.day)}
                </text>
              )}
            </g>
          );
        })}
      </svg>
    </figure>
  );
}

/** ⚠️ WHY, NOT JUST HOW MANY. A refusal count with no reason is not actionable. */
function Reasons({ data }: { data: VoiceUsage }) {
  const worst = Math.max(...data.reasons.map((r) => r.count));

  return (
    <div className="rounded-xl border border-black/10 bg-white p-4 dark:border-white/10 dark:bg-neutral-900">
      <p className="mb-3 text-sm font-medium">Why notes were refused</p>
      <ul className="space-y-2">
        {data.reasons.map((r) => (
          <li key={r.reason} className="flex items-center gap-3">
            <span className="w-14 shrink-0 text-right text-sm font-medium tabular-nums">
              {r.count.toLocaleString()}
            </span>
            <span
              aria-hidden
              className="h-2 shrink-0 rounded-sm viz-fill-3"
              style={{ width: `${Math.max(4, (r.count / worst) * 40)}%` }}
            />
            <span className="text-sm text-neutral-600 dark:text-neutral-400">
              {REASON[r.reason] ?? r.reason}
            </span>
          </li>
        ))}
      </ul>
      <p className="mt-3 text-xs leading-snug text-neutral-500">
        Every one of these was answered — the diner was told their order was not
        added, rather than left in silence. A reason climbing here is a change in
        the world, not a change in the code.
      </p>
    </div>
  );
}
