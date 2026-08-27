"use client";

import { useEffect, useState } from "react";

import { PageHeader } from "@/components/PageHeader";
import {
  ApiError,
  getWhatsAppConnection,
  type WhatsAppConnection,
} from "@/lib/api";
import { STATUS_LABEL, TONE_CLASS } from "@/lib/whatsapp";

/**
 * The restaurant's WhatsApp number, as the restaurant sees it.
 *
 * READ ONLY, AND THAT IS THE FEATURE. This page used to carry Connect, Check
 * again and Disconnect buttons driving the old signup flow. Onboarding now
 * happens in exactly one place — a NOKVO rep runs Meta's Embedded Signup with
 * the owner — so a second set of controls here would be a second door into the
 * same state machine, and one of them could retire a live connection in the
 * middle of a dinner service.
 *
 * IT ALSO NO LONGER POLLS. Polling existed because the merchant was the one
 * advancing the flow and wanted to see it move. Nothing on this page advances
 * anything now, so a page left open is not a background load generator.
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
    </>
  );
}
