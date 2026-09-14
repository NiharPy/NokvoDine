"use client";

import { useState } from "react";

import { formatPaise } from "@/lib/money";
import { ApiError, marketingCancel, type MarketingCampaign } from "@/lib/api";

/**
 * What has been sent, and what it actually reached.
 *
 * ⚠️ SENT, SKIPPED AND CREDITED ARE THREE NUMBERS AND ARE SHOWN AS THREE.
 * "You paid for 415 and 412 arrived" is the question this table exists to
 * answer before anybody has to ask it — and the answer is usually "three
 * people replied STOP after you paid, so they were skipped and you were
 * credited". A single "sent" column would make that look like a failure.
 */

const LABEL: Record<MarketingCampaign["status"], string> = {
  draft: "Draft",
  awaiting_payment: "Awaiting payment",
  paid: "Paid — starting",
  sending: "Sending",
  sent: "Sent",
  cancelled: "Cancelled",
  failed: "Could not send",
};

const TONE: Record<MarketingCampaign["status"], string> = {
  draft: "text-neutral-500",
  awaiting_payment: "text-amber-600 dark:text-amber-400",
  paid: "text-neutral-900 dark:text-neutral-100",
  sending: "text-neutral-900 dark:text-neutral-100",
  sent: "text-green-700 dark:text-green-400",
  cancelled: "text-neutral-500",
  failed: "text-red-600 dark:text-red-400",
};

export default function History({
  campaigns,
  onChanged,
}: {
  campaigns: MarketingCampaign[];
  onChanged: () => void;
}) {
  const [problem, setProblem] = useState<string | null>(null);

  async function cancel(id: number) {
    try {
      await marketingCancel(id);
      onChanged();
    } catch (err) {
      setProblem(
        err instanceof ApiError ? err.message : "Could not cancel that campaign.",
      );
    }
  }

  return (
    <div className="rounded-xl border border-black/10 bg-white dark:border-white/10 dark:bg-neutral-900">
      <p className="border-b border-black/10 px-4 py-3 text-sm font-medium dark:border-white/10">
        Campaigns
      </p>
      {problem && (
        <p className="px-4 py-2 text-sm text-red-600 dark:text-red-400">{problem}</p>
      )}
      <div className="overflow-x-auto">
        <table className="w-full text-sm">
          <thead>
            <tr className="text-left text-xs text-neutral-500">
              <th className="px-4 py-2 font-medium">When</th>
              <th className="px-4 py-2 font-medium">Message</th>
              <th className="px-4 py-2 font-medium">Who</th>
              <th className="px-4 py-2 text-right font-medium">Paid</th>
              <th className="px-4 py-2 text-right font-medium">Reached</th>
              <th className="px-4 py-2 font-medium">Status</th>
              <th className="px-4 py-2" />
            </tr>
          </thead>
          <tbody>
            {campaigns.map((c) => (
              <tr
                key={c.id}
                className="border-t border-black/5 align-top dark:border-white/5"
              >
                <td className="whitespace-nowrap px-4 py-3 text-neutral-500">
                  {new Date(c.created_at).toLocaleDateString("en-IN", {
                    day: "numeric",
                    month: "short",
                  })}
                </td>
                <td className="max-w-xs px-4 py-3">
                  <span className="block text-xs text-neutral-500">
                    {c.shape_label}
                  </span>
                  <span className="line-clamp-2">{c.message}</span>
                </td>
                <td className="px-4 py-3 text-neutral-500">
                  {c.segment_label ?? "—"}
                </td>
                <td className="whitespace-nowrap px-4 py-3 text-right tabular-nums">
                  {formatPaise(c.amount_paise)}
                  {c.credit_applied_paise > 0 && (
                    <span className="block text-xs text-neutral-500">
                      + {formatPaise(c.credit_applied_paise)} credit
                    </span>
                  )}
                </td>
                <td className="whitespace-nowrap px-4 py-3 text-right tabular-nums">
                  {c.sent_count.toLocaleString()} / {c.recipients_quoted.toLocaleString()}
                  {(c.skipped_count > 0 || c.failed_count > 0) && (
                    <span className="block text-xs text-neutral-500">
                      {c.skipped_count > 0 && `${c.skipped_count} skipped`}
                      {c.skipped_count > 0 && c.failed_count > 0 && " · "}
                      {c.failed_count > 0 && `${c.failed_count} failed`}
                    </span>
                  )}
                  {c.credited_paise > 0 && (
                    <span className="block text-xs text-neutral-500">
                      {formatPaise(c.credited_paise)} credited back
                    </span>
                  )}
                </td>
                <td className={`whitespace-nowrap px-4 py-3 ${TONE[c.status]}`}>
                  {LABEL[c.status]}
                  {c.last_error && (
                    <span className="block max-w-[16rem] text-xs text-neutral-500">
                      {c.last_error}
                    </span>
                  )}
                </td>
                <td className="px-4 py-3 text-right">
                  {(c.status === "draft" || c.status === "awaiting_payment") && (
                    <button
                      onClick={() => cancel(c.id)}
                      className="text-xs text-neutral-500 underline hover:text-neutral-800 dark:hover:text-neutral-200"
                    >
                      Cancel
                    </button>
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <p className="border-t border-black/5 px-4 py-3 text-xs leading-snug text-neutral-500 dark:border-white/5">
        ⚠️ Skipped means a diner replied STOP, or had already had their
        promotions for the week, after you paid. They were not messaged and you
        were credited — the credit comes off your next campaign automatically.
      </p>
    </div>
  );
}
