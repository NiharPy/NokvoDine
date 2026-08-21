"use client";

import { useCallback, useEffect, useRef, useState } from "react";

import { PageHeader } from "@/components/PageHeader";
import {
  ApiError,
  CONNECTION_IN_PROGRESS,
  connectWhatsApp,
  disconnectWhatsApp,
  getWhatsAppConnection,
  refreshWhatsApp,
  type ConnectionStatus,
  type WhatsAppConnection,
} from "@/lib/api";

/**
 * Connecting a restaurant's own WhatsApp number.
 *
 * This page renders state and posts intent. It computes nothing — no provider
 * choice, no readiness judgement, no decision about whether a signup link is
 * still usable. All of that is the backend's, per the project's one rule
 * (README §3): business logic lives in FastAPI, Next.js renders.
 *
 * WHILE SIGNUP IS IN FLIGHT THE PAGE POLLS, because Gupshup provides no
 * completion webhook — the server reconciler is what eventually notices, and
 * this is how the merchant sees it within seconds rather than after a poll
 * interval. Polling stops the moment the connection reaches a settled state,
 * so a page left open overnight is not a background load generator.
 */

const POLL_MS = 4000;

const STATUS_COPY: Record<ConnectionStatus, { label: string; tone: Tone; blurb: string }> = {
  not_connected: {
    label: "Not connected",
    tone: "idle",
    blurb: "Connect your restaurant's WhatsApp number to start taking orders.",
  },
  pending: {
    label: "Getting ready",
    tone: "busy",
    blurb: "Setting up your WhatsApp account.",
  },
  link_sent: {
    label: "Waiting for you",
    tone: "busy",
    blurb:
      "Open the signup link and follow the steps. You'll accept the terms first, then Meta will ask you to confirm your business and your phone number.",
  },
  awaiting_meta: {
    label: "Waiting on Meta",
    tone: "busy",
    blurb:
      "Meta is reviewing your business details. This can take anywhere from a few minutes to a couple of days — you don't need to keep this page open.",
  },
  live: {
    label: "Live",
    tone: "good",
    blurb: "Your number is connected. Diners can message you now.",
  },
  suspended: {
    label: "Suspended",
    tone: "bad",
    blurb:
      "Meta has flagged this account, so messages are not going out. This usually resolves once the flag is cleared.",
  },
  migrating: {
    label: "Moving providers",
    tone: "busy",
    blurb:
      "Your connection is being moved. Orders keep working throughout — nothing is paused.",
  },
  retired: {
    label: "Disconnected",
    tone: "idle",
    blurb: "This number is no longer connected. You can connect again at any time.",
  },
};

type Tone = "idle" | "busy" | "good" | "bad";

const TONE_CLASS: Record<Tone, string> = {
  idle: "bg-neutral-500/10 text-neutral-600 dark:text-neutral-300",
  busy: "bg-amber-500/10 text-amber-700 dark:text-amber-300",
  good: "bg-emerald-500/10 text-emerald-700 dark:text-emerald-300",
  bad: "bg-red-500/10 text-red-700 dark:text-red-300",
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
  const [busy, setBusy] = useState(false);

  // Held in a ref, and written from an effect rather than during render, so
  // the polling interval does not have to list `connection` as a dependency.
  // With it in the dependency array the interval is torn down and rebuilt on
  // every response, which drifts the cadence and can double-fire.
  const status = useRef<ConnectionStatus>("not_connected");

  useEffect(() => {
    status.current = connection?.status ?? "not_connected";
  }, [connection]);

  const apply = useCallback((next: WhatsAppConnection) => {
    setConnection(next);
    setError(null);
  }, []);

  const fail = useCallback((err: unknown) => {
    // A 409 is the expected answer for an account with no restaurant yet, and
    // for a refresh before anything is connected. Not an error to shout about
    // — the page simply has nothing to show.
    if (err instanceof ApiError && err.status === 409) return;
    setError(
      err instanceof ApiError ? err.message : "Could not load the connection.",
    );
  }, []);

  useEffect(() => {
    let active = true;
    getWhatsAppConnection()
      .then((next) => active && apply(next))
      .catch((err) => active && fail(err));
    return () => {
      active = false;
    };
  }, [apply, fail]);

  useEffect(() => {
    const timer = setInterval(() => {
      if (!CONNECTION_IN_PROGRESS.includes(status.current)) return;
      refreshWhatsApp().then(apply).catch(fail);
    }, POLL_MS);
    return () => clearInterval(timer);
  }, [apply, fail]);

  async function act(fn: () => Promise<WhatsAppConnection>) {
    setBusy(true);
    setError(null);
    try {
      apply(await fn());
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "That didn't work.");
    } finally {
      setBusy(false);
    }
  }

  const copy = STATUS_COPY[connection?.status ?? "not_connected"];
  const canConnect =
    !connection || ["not_connected", "retired"].includes(connection.status);

  return (
    <>
      <PageHeader
        title="WhatsApp"
        subtitle="Connect the number diners message to place orders."
      />

      {error && (
        <p
          role="alert"
          className="mb-6 rounded-lg border border-red-500/30 bg-red-500/10 px-3 py-2 text-sm text-red-700 dark:text-red-300"
        >
          {error}
        </p>
      )}

      {connection === null && !error && (
        <p className="text-sm text-neutral-500">Loading…</p>
      )}

      {connection && (
        <div className="rounded-xl border border-black/10 bg-white p-5 dark:border-white/10 dark:bg-neutral-900">
          <div className="flex flex-wrap items-center gap-3">
            <span
              className={`rounded-full px-2.5 py-1 text-xs font-medium ${TONE_CLASS[copy.tone]}`}
            >
              {copy.label}
            </span>
            {connection.display_phone_number && (
              <span className="text-sm tabular-nums text-neutral-600 dark:text-neutral-300">
                {connection.display_phone_number}
              </span>
            )}
          </div>

          <p className="mt-3 max-w-prose text-sm text-neutral-600 dark:text-neutral-300">
            {copy.blurb}
          </p>

          {connection.status === "live" && (
            <dl className="mt-5 grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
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

          {/*
            Shown only when it is TRUE, and only when live. "Your account is
            portable" is a promise about what happens if you leave, and it is
            only worth making where the backend has actually confirmed the
            WABA belongs to this restaurant rather than to the provider.
          */}
          {connection.status === "live" && connection.portable && (
            <p className="mt-4 max-w-prose text-xs text-neutral-500">
              This WhatsApp account belongs to your business, not to us. If you
              ever leave, the number and its history go with you.
            </p>
          )}

          {connection.status === "live" && !connection.subscription_verified && (
            <p className="mt-4 max-w-prose rounded-lg border border-amber-500/30 bg-amber-500/10 px-3 py-2 text-xs text-amber-700 dark:text-amber-300">
              Incoming messages are not confirmed as reaching us yet. Try
              &ldquo;Check again&rdquo; — if it persists, contact support before
              sharing this number with diners.
            </p>
          )}

          <div className="mt-6 flex flex-wrap gap-3">
            {canConnect && (
              <button
                type="button"
                disabled={busy}
                onClick={() => void act(connectWhatsApp)}
                className="rounded-lg bg-neutral-900 px-4 py-2 text-sm font-medium text-white disabled:opacity-50 dark:bg-white dark:text-neutral-900"
              >
                {busy ? "Working…" : "Connect WhatsApp"}
              </button>
            )}

            {connection.signup_url && (
              <a
                href={connection.signup_url}
                target="_blank"
                rel="noopener noreferrer"
                className="rounded-lg bg-neutral-900 px-4 py-2 text-sm font-medium text-white dark:bg-white dark:text-neutral-900"
              >
                Open signup
              </a>
            )}

            {connection.connected || connection.signup_url ? (
              <button
                type="button"
                disabled={busy}
                onClick={() => void act(refreshWhatsApp)}
                className="rounded-lg border border-black/10 px-4 py-2 text-sm font-medium disabled:opacity-50 dark:border-white/15"
              >
                Check again
              </button>
            ) : null}

            {connection.connected && (
              <button
                type="button"
                disabled={busy}
                onClick={() => void act(disconnectWhatsApp)}
                className="rounded-lg border border-red-500/30 px-4 py-2 text-sm font-medium text-red-700 disabled:opacity-50 dark:text-red-300"
              >
                Disconnect
              </button>
            )}
          </div>

          {connection.last_error && (
            <p className="mt-4 max-w-prose text-xs text-neutral-500">
              Last problem: {connection.last_error}
            </p>
          )}
        </div>
      )}
    </>
  );
}
