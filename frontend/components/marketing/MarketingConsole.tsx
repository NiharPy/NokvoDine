"use client";

import { useCallback, useEffect, useState } from "react";

import Composer from "@/components/marketing/Composer";
import History from "@/components/marketing/History";
import { EmptyState, PageHeader } from "@/components/PageHeader";
import { formatPaise } from "@/lib/money";
import {
  ApiError,
  marketingHistory,
  marketingReady,
  type MarketingCampaign,
  type MarketingReady,
} from "@/lib/api";

/**
 * Campaigns to past diners over WhatsApp.
 *
 * This page was an `EmptyState` from 2026-08-17 to 2026-09-14 listing four
 * blockers. The first — Advanced `whatsapp_business_management` — cleared on
 * 2026-08-26; README §127 and §128 built the other three.
 *
 * ⚠️ THE TWO EMPTY STATES BELOW ARE NOT THE SAME EMPTY, and telling them apart
 * is most of this page's job. "Meta has not approved your templates yet" is
 * something to WAIT for; "nobody has opted in yet" is something to UNDERSTAND —
 * consent is collected at checkout and the list fills as diners order. A single
 * "nothing here" would send an owner to support for the wrong one.
 */
export default function MarketingConsole() {
  const [ready, setReady] = useState<MarketingReady | null>(null);
  const [campaigns, setCampaigns] = useState<MarketingCampaign[]>([]);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(() => {
    marketingReady()
      .then((body) => {
        setReady(body);
        setError(null);
      })
      .catch((err) =>
        setError(
          err instanceof ApiError ? err.message : "Could not load marketing.",
        ),
      );
    marketingHistory()
      .then(setCampaigns)
      .catch(() => setCampaigns([]));
  }, []);

  useEffect(load, [load]);

  const approved = ready?.shapes.filter((s) => s.status === "APPROVED") ?? [];
  const waiting = ready?.shapes.filter(
    (s) => s.status !== "APPROVED" && s.status !== "REJECTED",
  ) ?? [];
  const rejected = ready?.shapes.filter((s) => s.status === "REJECTED") ?? [];

  return (
    <>
      <PageHeader
        title="Marketing"
        subtitle="Campaigns to past diners over WhatsApp."
      />

      {error && (
        <p className="mb-4 text-sm text-red-600 dark:text-red-400">{error}</p>
      )}

      {ready && (
        <div className="mb-6 flex flex-wrap items-baseline gap-x-6 gap-y-1 text-sm text-neutral-500">
          <p>
            <span className="font-medium tabular-nums text-neutral-900 dark:text-neutral-100">
              {ready.audience_total.toLocaleString()}
            </span>{" "}
            diners have opted in
          </p>
          <p>
            {formatPaise(ready.price_paise_each)} per message
          </p>
          {ready.credit_paise > 0 && (
            <p>
              <span className="font-medium tabular-nums text-neutral-900 dark:text-neutral-100">
                {formatPaise(ready.credit_paise)}
              </span>{" "}
              credit from earlier campaigns
            </p>
          )}
        </div>
      )}

      {/* ---- the plan does not include it */}
      {ready && !ready.plan_allows && (
        <EmptyState
          title="Marketing is not part of your plan"
          needs={[
            "The 3-month plan and above include WhatsApp marketing",
            "Your diners' opt-ins are kept either way — nothing is lost",
          ]}
        >
          {ready.plan_label
            ? `${ready.plan_label} covers NOKVO Dine ordering. `
            : ""}
          Campaigns to your past diners are unlocked from the 3-month plan
          onwards. Talk to NOKVO and it switches on here.
        </EmptyState>
      )}

      {/* ---- nothing approved yet: wait, or act */}
      {ready && ready.plan_allows && approved.length === 0 && (
        <EmptyState
          title={
            rejected.length > 0
              ? "Meta turned a message type down"
              : "Your message types are still with Meta"
          }
          needs={[
            ...waiting.map((s) => `${s.label} — ${s.status.toLowerCase()}`),
            ...rejected.map(
              (s) => `${s.label} — rejected${s.rejection_reason ? `: ${s.rejection_reason}` : ""}`,
            ),
          ]}
        >
          WhatsApp reviews every promotional message type by hand before it can
          be sent, which usually takes a few hours. Nothing is needed from you
          while it does — this page starts working on its own once they are
          approved.
        </EmptyState>
      )}

      {/* ---- approved, but nobody to send to */}
      {ready && ready.plan_allows && approved.length > 0 && ready.audience_total === 0 && (
        <EmptyState
          title="Nobody has opted in yet"
          needs={[
            "A diner ticks “Send me offers” when they place an order",
            "Diners who ordered before that box existed are asked once, in chat",
            "Anyone who replies STOP is removed everywhere, immediately",
          ]}
        >
          You can only message diners who asked to hear from you — having
          ordered from you is not the same thing, under India&rsquo;s data
          protection law or under WhatsApp&rsquo;s rules. This list fills as
          diners order.
        </EmptyState>
      )}

      {ready && ready.plan_allows && approved.length > 0 && ready.audience_total > 0 && (
        <Composer ready={ready} onDone={load} />
      )}

      {campaigns.length > 0 && (
        <div className="mt-8">
          <History campaigns={campaigns} onChanged={load} />
        </div>
      )}

      {!ready && !error && (
        <p className="text-sm text-neutral-500">Loading…</p>
      )}
    </>
  );
}
