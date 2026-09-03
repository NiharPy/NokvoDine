"use client";

import { useEffect, useState } from "react";

import { PageHeader } from "@/components/PageHeader";
import {
  ApiError,
  getWhatsAppConnection,
  setWhatsAppBot,
  type WhatsAppConnection,
} from "@/lib/api";
import { STATUS_LABEL, TONE_CLASS } from "@/lib/whatsapp";

/**
 * The restaurant's WhatsApp number, as the restaurant sees it.
 *
 * THE CONNECTION ITSELF IS STILL READ ONLY. This page used to carry Connect,
 * Check again and Disconnect buttons driving the old signup flow. Onboarding
 * happens in exactly one place — a NOKVO rep runs Meta's Embedded Signup with
 * the owner — so a second set of controls over `waba_id` / `phone_number_id`
 * / `status` here would be a second door into the same state machine, and one
 * of them could retire a live connection mid-service.
 *
 * ⚠️ THE BOT SWITCH BELOW IS NOT THAT DOOR, on purpose. It flips one boolean
 * (`WhatsAppAccount.bot_enabled`), touches no `ConnectionStatus`, calls no
 * Graph API, and cannot connect, migrate or retire anything — it decides
 * whether the ordering bot answers, which is the owner's call to make without
 * a rep in the loop. See `PATCH /api/whatsapp/bot`.
 *
 * IT ALSO NO LONGER POLLS. Polling existed because the merchant was the one
 * advancing the flow and wanted to see it move. Nothing on this page advances
 * the CONNECTION now, so a page left open is not a background load generator
 * for that; the bot switch below is a plain user-triggered save, same as
 * everything else in the console.
 *
 * Copy is addressed to the owner throughout, which is why the status blurbs
 * live here rather than in `lib/whatsapp.ts` — a rep scanning a staff list is
 * not the audience for "your number".
 */
const BLURB: Record<string, string> = {
  not_connected:
    "NOKVO sets this up with you — your account manager will connect your number when they visit.",
  pending: "Setting up your WhatsApp account.",
  link_sent: "Your signup is in progress.",
  awaiting_meta:
    "Meta is reviewing your business details. This can take anywhere from a few minutes to a couple of days — nothing is needed from you here.",
  live: "Your number is connected. Diners can message you now.",
  suspended:
    "Meta has flagged this account, so messages are not going out. Your account manager has been notified.",
  migrating:
    "Your connection is being moved. Orders keep working throughout — nothing is paused.",
  retired:
    "This number is no longer connected. Talk to your account manager to set it up again.",
};

function Field({ label, value }: { label: string; value: string | null }) {
  if (!value) return null;
  return (
    <div>
      <p className="text-xs uppercase tracking-wide text-neutral-500">{label}</p>
      <p className="mt-1 text-sm tabular-nums">{value}</p>
    </div>
  );
}

export default function WhatsAppPage() {
  const [connection, setConnection] = useState<WhatsAppConnection | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [botBusy, setBotBusy] = useState(false);
  const [botError, setBotError] = useState<string | null>(null);

  useEffect(() => {
    let active = true;
    getWhatsAppConnection()
      .then((next) => {
        if (!active) return;
        setConnection(next);
        setError(null);
      })
      .catch((err) => {
        if (!active) return;
        // A 409 means this account has no restaurant yet — nothing to show, not
        // something to shout about.
        if (err instanceof ApiError && err.status === 409) return;
        setError(
          err instanceof ApiError ? err.message : "Could not load the connection.",
        );
      });
    return () => {
      active = false;
    };
  }, []);

  async function toggleBot() {
    if (!connection || botBusy) return;
    setBotBusy(true);
    setBotError(null);
    try {
      // No optimistic flip — replace with what the server actually saved,
      // same pattern as everywhere else in this console.
      setConnection(await setWhatsAppBot(!connection.bot_enabled));
    } catch (err) {
      setBotError(
        err instanceof ApiError ? err.message : "Could not save that change.",
      );
    } finally {
      setBotBusy(false);
    }
  }

  const status = connection?.status ?? "not_connected";
  const { label, tone } = STATUS_LABEL[status];

  return (
    <>
      <PageHeader
        title="WhatsApp"
        subtitle="The number diners message to order from you."
      />

      {error && (
        <p
          role="alert"
          className="mb-5 rounded-lg border border-red-500/30 bg-red-500/10 px-3 py-2 text-sm text-red-700 dark:text-red-300"
        >
          {error}
        </p>
      )}

      {!connection && !error && (
        <p className="text-sm text-neutral-500">Loading…</p>
      )}

      {connection && (
        <section className="rounded-xl border border-black/10 bg-white p-5 dark:border-white/10 dark:bg-neutral-900">
          <div className="flex flex-wrap items-center gap-3">
            <span className={`rounded-full px-2.5 py-0.5 text-xs ${TONE_CLASS[tone]}`}>
              {label}
            </span>
            {connection.display_phone_number && (
              <span className="text-sm tabular-nums text-neutral-600 dark:text-neutral-400">
                {connection.display_phone_number}
              </span>
            )}
          </div>

          <p className="mt-3 max-w-prose text-sm text-neutral-600 dark:text-neutral-400">
            {BLURB[status]}
          </p>

          {connection.connected && (
            <dl className="mt-6 grid gap-5 sm:grid-cols-3">
              <Field label="Business name" value={connection.verified_name} />
              <Field label="Quality" value={connection.quality_rating} />
              <Field label="Messaging limit" value={connection.messaging_limit} />
              <Field
                label="Live since"
                value={
                  connection.went_live_at
                    ? new Date(connection.went_live_at).toLocaleDateString()
                    : null
                }
              />
            </dl>
          )}
        </section>
      )}

      {connection && connection.connected && (
        <section
          className={`mt-6 rounded-xl border p-5 transition ${
            connection.bot_enabled
              ? "border-black/10 bg-white dark:border-white/10 dark:bg-neutral-900"
              : "border-amber-500/40 bg-amber-500/5"
          }`}
        >
          <div className="flex flex-wrap items-start justify-between gap-4">
            <div className="min-w-0">
              <h2 className="text-sm font-semibold uppercase tracking-wide text-neutral-500">
                Ordering bot
              </h2>
              <p className="mt-2 text-base font-medium">
                {connection.bot_enabled ? "Replying to diners" : "Switched off"}
              </p>
              <p className="mt-1 max-w-prose text-sm text-neutral-600 dark:text-neutral-400">
                {connection.bot_enabled
                  ? "The bot answers diners on this number. Turn it off if you want to run the conversation yourself for a while."
                  : "The bot has stopped answering diners on this number. Orders already placed still get their updates — nothing about a delivery in progress is affected."}
              </p>
            </div>

            {/* Same accessible switch as the staff console's self-delivery
                toggle: a real checkbox underneath, visually a switch. */}
            <label className="flex shrink-0 cursor-pointer items-center gap-3">
              <span className="text-sm text-neutral-600 dark:text-neutral-400">
                {connection.bot_enabled ? "On" : "Off"}
              </span>
              <span className="relative inline-flex">
                <input
                  type="checkbox"
                  role="switch"
                  checked={connection.bot_enabled}
                  disabled={botBusy}
                  onChange={toggleBot}
                  aria-label="Bot replies to diners on WhatsApp"
                  className="peer sr-only"
                />
                <span
                  aria-hidden
                  className="block h-7 w-12 rounded-full bg-neutral-300 transition peer-checked:bg-emerald-500 peer-focus-visible:ring-2 peer-focus-visible:ring-emerald-500/50 peer-focus-visible:ring-offset-2 peer-disabled:opacity-50 dark:bg-neutral-700"
                />
                <span
                  aria-hidden
                  className="pointer-events-none absolute left-0.5 top-0.5 block h-6 w-6 rounded-full bg-white shadow transition peer-checked:translate-x-5"
                />
              </span>
            </label>
          </div>

          {botError && (
            <p
              role="alert"
              className="mt-4 rounded-lg border border-red-500/30 bg-red-500/10 px-3 py-2 text-sm text-red-700 dark:text-red-300"
            >
              {botError}
            </p>
          )}
        </section>
      )}
    </>
  );
}
