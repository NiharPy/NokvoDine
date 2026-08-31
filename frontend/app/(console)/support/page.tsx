"use client";

import { useCallback, useEffect, useState } from "react";

import { PageHeader } from "@/components/PageHeader";
import {
  ApiError,
  closeTicket,
  getTicketSummary,
  getTickets,
  respondToTicket,
  type Ticket,
  type TicketSummary,
} from "@/lib/api";
import { timeAgo } from "@/lib/money";

/**
 * Support tickets: what diners said went wrong, and answering them.
 *
 * ⚠️ ANSWERING IS NOT OPTIONAL HOUSEKEEPING. A ticket left open past the SLA
 * costs this restaurant visibility in discovery — it ranks below equivalent
 * kitchens that answered theirs. That is the first reputation signal in a sort
 * that was otherwise distance and alphabet, so the page says so plainly rather
 * than letting the drop in orders be a mystery.
 *
 * ⚠️ OLDEST OPEN FIRST, WHICH IS THE OPPOSITE OF THE ORDERS BOARD. There the
 * newest order is the one being cooked. Here the oldest open ticket is the one
 * closest to costing them something, and the one somebody has been waiting on
 * longest.
 *
 * ⚠️ AND THE EMAIL IS NOT SENT YET. There is no mail vendor on this deployment,
 * so this page is the only place a ticket appears. That is stated on the page
 * itself — a rep who never opens the console never finds out, and the penalty
 * punishes exactly that.
 */
export default function SupportPage() {
  const [tickets, setTickets] = useState<Ticket[] | null>(null);
  const [summary, setSummary] = useState<TicketSummary | null>(null);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    try {
      const [rows, counts] = await Promise.all([
        getTickets(),
        getTicketSummary(),
      ]);
      setTickets(rows);
      setSummary(counts);
      setError(null);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Could not load tickets.");
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  return (
    <>
      <PageHeader
        title="Customer Support"
        subtitle="What diners told you went wrong, and what you said back."
      />

      {summary && summary.overdue > 0 && (
        <p
          role="status"
          className="mb-6 rounded-lg border border-amber-500/40 bg-amber-500/10 px-3 py-2 text-sm text-amber-800 dark:text-amber-300"
        >
          <strong>
            {summary.overdue} ticket{summary.overdue === 1 ? "" : "s"} waiting
            more than a day.
          </strong>{" "}
          While they sit unanswered you show up lower when diners search — reply
          to any of them and that lifts straight away.
        </p>
      )}

      {error && (
        <p
          role="alert"
          className="mb-6 rounded-lg border border-red-500/30 bg-red-500/10 px-3 py-2 text-sm text-red-700 dark:text-red-300"
        >
          {error}
        </p>
      )}

      {tickets === null ? (
        <p className="text-sm text-neutral-500">Loading tickets…</p>
      ) : tickets.length === 0 ? (
        <p className="max-w-prose rounded-xl border border-black/10 bg-white p-5 text-sm text-neutral-600 dark:border-white/10 dark:bg-neutral-900 dark:text-neutral-400">
          Nothing yet. Diners can report a problem from the order tracker they
          get on WhatsApp, and it lands here.
        </p>
      ) : (
        <ul className="grid gap-4">
          {tickets.map((ticket) => (
            <TicketCard key={ticket.id} ticket={ticket} onChange={load} />
          ))}
        </ul>
      )}

      <p className="mt-8 max-w-prose text-sm text-neutral-500">
        Tickets appear here only. Email to your support contact isn&rsquo;t
        switched on yet, so check this page — or somebody may be waiting.
      </p>
    </>
  );
}

function TicketCard({
  ticket,
  onChange,
}: {
  ticket: Ticket;
  onChange: () => Promise<void>;
}) {
  const [reply, setReply] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const open = ticket.status === "open";

  async function run(action: () => Promise<unknown>) {
    setBusy(true);
    setError(null);
    try {
      await action();
      setReply("");
      await onChange();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Could not send that.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <li
      className={`rounded-xl border p-5 ${
        ticket.overdue
          ? "border-amber-500/40 bg-amber-500/5"
          : "border-black/10 bg-white dark:border-white/10 dark:bg-neutral-900"
      }`}
    >
      <div className="flex flex-wrap items-baseline justify-between gap-x-3 gap-y-1">
        <p className="text-sm text-neutral-500">
          <span className="font-mono font-medium text-neutral-700 dark:text-neutral-300">
            {ticket.order_code}
          </span>{" "}
          · {ticket.diner_name ?? ticket.diner_wa_id} · {timeAgo(ticket.created_at)}
        </p>
        <span
          className={`rounded-full border px-2 py-0.5 text-xs ${
            ticket.overdue
              ? "border-amber-500/40 bg-amber-500/10 text-amber-700 dark:text-amber-300"
              : open
                ? "border-blue-500/40 bg-blue-500/10 text-blue-700 dark:text-blue-300"
                : "border-emerald-500/40 bg-emerald-500/10 text-emerald-700 dark:text-emerald-300"
          }`}
        >
          {ticket.overdue
            ? "Waiting over a day"
            : ticket.status === "open"
              ? "Open"
              : ticket.status === "answered"
                ? "Answered"
                : "Closed"}
        </span>
      </div>

      <p className="mt-3 whitespace-pre-wrap text-base">{ticket.body}</p>

      {ticket.response && (
        <div className="mt-4 border-l-2 border-emerald-500/40 pl-3">
          <p className="whitespace-pre-wrap text-sm text-neutral-700 dark:text-neutral-300">
            {ticket.response}
          </p>
          <p className="mt-1 text-xs text-neutral-500">
            {ticket.responded_by ?? "Someone"}
            {ticket.answered_at && ` · ${timeAgo(ticket.answered_at)}`}
          </p>
        </div>
      )}

      {open && (
        <div className="mt-4">
          <textarea
            value={reply}
            onChange={(event) => setReply(event.target.value)}
            rows={3}
            maxLength={2000}
            placeholder="Reply to the diner. This goes to their WhatsApp."
            className="w-full rounded-lg border border-black/15 bg-white px-3 py-2 text-sm dark:border-white/15 dark:bg-neutral-950"
          />
          <div className="mt-2 flex flex-wrap items-center gap-2">
            <button
              onClick={() => void run(() => respondToTicket(ticket.id, reply.trim()))}
              disabled={reply.trim().length === 0 || busy}
              className="rounded-lg bg-neutral-900 px-4 py-2 text-sm text-white transition hover:bg-neutral-700 disabled:cursor-not-allowed disabled:opacity-50 dark:bg-white dark:text-neutral-900 dark:hover:bg-neutral-200"
            >
              {busy ? "Sending…" : "Send reply"}
            </button>
            <button
              onClick={() => void run(() => closeTicket(ticket.id))}
              disabled={busy}
              className="rounded-lg border border-black/15 px-4 py-2 text-sm transition hover:bg-black/5 disabled:opacity-50 dark:border-white/15 dark:hover:bg-white/5"
            >
              Close without replying
            </button>
            <span className="text-xs text-neutral-500">
              Use this if you sorted it out by phone.
            </span>
          </div>
        </div>
      )}

      {error && (
        <p role="alert" className="mt-2 text-sm text-red-700 dark:text-red-300">
          {error}
        </p>
      )}
    </li>
  );
}
