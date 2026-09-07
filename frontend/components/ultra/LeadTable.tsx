"use client";

import { useEffect, useState } from "react";

import {
  ApiError,
  adminLeads,
  updateAdminLead,
  type Lead,
  type LeadPage,
  type LeadStatus,
} from "@/lib/api";

const STATUSES: LeadStatus[] = ["new", "contacted", "onboarded", "declined"];
const PAGE_SIZE = 50;

/**
 * Public join-form submissions, visible to the account that owns intake.
 */
export default function LeadTable() {
  const [page, setPage] = useState<LeadPage | null>(null);
  const [status, setStatus] = useState<LeadStatus | "all">("all");
  const [offset, setOffset] = useState(0);
  const [busy, setBusy] = useState<number | null>(null);
  const [editing, setEditing] = useState<number | null>(null);
  const [note, setNote] = useState("");
  const [error, setError] = useState<string | null>(null);

  async function load(nextStatus = status, nextOffset = offset) {
    try {
      setPage(
        await adminLeads({
          status: nextStatus === "all" ? undefined : nextStatus,
          limit: PAGE_SIZE,
          offset: nextOffset,
        }),
      );
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Could not load leads.");
    }
  }

  useEffect(() => {
    let live = true;
    adminLeads({ limit: PAGE_SIZE })
      .then((result) => {
        if (live) setPage(result);
      })
      .catch((err) => {
        if (live) {
          setError(
            err instanceof ApiError ? err.message : "Could not load leads.",
          );
        }
      });
    return () => {
      live = false;
    };
  }, []);

  async function update(
    id: number,
    body: { status?: LeadStatus; rep_notes?: string | null },
  ) {
    setBusy(id);
    setError(null);
    try {
      await updateAdminLead(id, body);
      await load();
      setEditing(null);
      setNote("");
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "That did not work.");
    } finally {
      setBusy(null);
    }
  }

  const rows = page?.leads ?? [];
  const canGoBack = offset > 0;
  const canGoForward = Boolean(page && offset + rows.length < page.total);

  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex flex-wrap gap-2">
          <FilterButton
            active={status === "all"}
            label={`All ${page?.total ?? ""}`.trim()}
            onClick={() => {
              setStatus("all");
              setOffset(0);
              void load("all", 0);
            }}
          />
          {STATUSES.map((item) => (
            <FilterButton
              key={item}
              active={status === item}
              label={`${label(item)} ${page?.by_status[item] ?? 0}`}
              onClick={() => {
                setStatus(item);
                setOffset(0);
                void load(item, 0);
              }}
            />
          ))}
        </div>
        {page && (
          <p className="text-xs text-neutral-500">
            Showing {rows.length === 0 ? 0 : offset + 1}-
            {offset + rows.length} of {page.total}
          </p>
        )}
      </div>

      {error && <p className="text-sm text-red-600 dark:text-red-400">{error}</p>}

      <div className="overflow-x-auto">
        <table className="w-full min-w-[68rem] text-sm">
          <thead className="text-left text-xs uppercase tracking-wide text-neutral-500">
            <tr>
              <th className="pb-2 pr-4 font-medium">Restaurant</th>
              <th className="pb-2 pr-4 font-medium">Owner</th>
              <th className="pb-2 pr-4 font-medium">Location</th>
              <th className="pb-2 pr-4 font-medium">Volume</th>
              <th className="pb-2 pr-4 font-medium">Status</th>
              <th className="pb-2 pr-4 font-medium">Notes</th>
              <th className="pb-2 font-medium"></th>
            </tr>
          </thead>
          <tbody>
            {rows.map((lead) => (
              <LeadRow
                key={lead.id}
                lead={lead}
                busy={busy === lead.id}
                editing={editing === lead.id}
                note={note}
                setNote={setNote}
                onEdit={() => {
                  setEditing(lead.id);
                  setNote(lead.rep_notes ?? "");
                }}
                onCancel={() => {
                  setEditing(null);
                  setNote("");
                }}
                onUpdate={(body) => update(lead.id, body)}
              />
            ))}
          </tbody>
        </table>
        {page && rows.length === 0 && (
          <p className="py-4 text-sm text-neutral-500">No leads here yet.</p>
        )}
      </div>
      {page && page.total > PAGE_SIZE && (
        <div className="flex items-center gap-2">
          <button
            type="button"
            disabled={!canGoBack}
            onClick={() => {
              const previous = Math.max(0, offset - PAGE_SIZE);
              setOffset(previous);
              void load(status, previous);
            }}
            className="rounded-lg border border-black/15 px-3 py-1.5 text-sm disabled:opacity-50 dark:border-white/15"
          >
            Previous
          </button>
          <button
            type="button"
            disabled={!canGoForward}
            onClick={() => {
              const next = offset + PAGE_SIZE;
              setOffset(next);
              void load(status, next);
            }}
            className="rounded-lg border border-black/15 px-3 py-1.5 text-sm disabled:opacity-50 dark:border-white/15"
          >
            Next
          </button>
        </div>
      )}
    </div>
  );
}

function LeadRow({
  lead,
  busy,
  editing,
  note,
  setNote,
  onEdit,
  onCancel,
  onUpdate,
}: {
  lead: Lead;
  busy: boolean;
  editing: boolean;
  note: string;
  setNote: (next: string) => void;
  onEdit: () => void;
  onCancel: () => void;
  onUpdate: (body: { status?: LeadStatus; rep_notes?: string | null }) => void;
}) {
  return (
    <tr className="border-t border-black/5 align-top dark:border-white/5">
      <td className="py-3 pr-4">
        <span className="font-medium">{lead.restaurant_name}</span>
        <span className="mt-1 block text-xs text-neutral-500">
          {lead.cuisine ?? "Cuisine not given"}
        </span>
      </td>
      <td className="py-3 pr-4">
        <span>{lead.owner_name}</span>
        <a
          href={`https://wa.me/${lead.phone}`}
          className="mt-1 block text-xs text-neutral-500 underline underline-offset-2"
        >
          {lead.phone}
        </a>
      </td>
      <td className="py-3 pr-4 text-neutral-600 dark:text-neutral-400">
        {lead.area}
      </td>
      <td className="py-3 pr-4 text-neutral-600 dark:text-neutral-400">
        {lead.daily_orders ?? "—"}
      </td>
      <td className="py-3 pr-4">
        <select
          value={lead.status}
          disabled={busy}
          onChange={(event) =>
            onUpdate({ status: event.target.value as LeadStatus })
          }
          className="rounded-lg border border-black/15 bg-transparent px-2 py-1 text-sm dark:border-white/15"
        >
          {STATUSES.map((status) => (
            <option key={status} value={status}>
              {label(status)}
            </option>
          ))}
        </select>
      </td>
      <td className="py-3 pr-4">
        {lead.notes && (
          <p className="max-w-xs text-neutral-700 dark:text-neutral-300">
            {lead.notes}
          </p>
        )}
        {editing ? (
          <div className="mt-2 space-y-2">
            <textarea
              value={note}
              onChange={(event) => setNote(event.target.value)}
              rows={3}
              maxLength={2000}
              disabled={busy}
              className="w-full min-w-[14rem] rounded-lg border border-black/15 bg-transparent px-2 py-1 text-sm dark:border-white/15"
            />
            <div className="flex gap-2">
              <button
                type="button"
                disabled={busy}
                onClick={() => onUpdate({ rep_notes: note.trim() || null })}
                className="rounded border border-black/15 px-2 py-1 text-xs dark:border-white/15"
              >
                Save note
              </button>
              <button
                type="button"
                disabled={busy}
                onClick={onCancel}
                className="text-xs text-neutral-500 underline underline-offset-2"
              >
                Cancel
              </button>
            </div>
          </div>
        ) : lead.rep_notes ? (
          <p className="mt-2 max-w-xs text-xs text-neutral-500">
            {lead.rep_notes}
          </p>
        ) : null}
      </td>
      <td className="py-3">
        {!editing && (
          <button
            type="button"
            disabled={busy}
            onClick={onEdit}
            className="rounded-lg border border-black/15 px-3 py-1.5 text-xs dark:border-white/15"
          >
            {lead.rep_notes ? "Edit note" : "Add note"}
          </button>
        )}
      </td>
    </tr>
  );
}

function FilterButton({
  active,
  label,
  onClick,
}: {
  active: boolean;
  label: string;
  onClick: () => void;
}) {
  return (
    <button
      type="button"
      onClick={onClick}
      className={`rounded-full border px-3 py-1.5 text-xs font-medium transition ${
        active
          ? "border-neutral-900 bg-neutral-900 text-white dark:border-white dark:bg-white dark:text-neutral-900"
          : "border-black/10 text-neutral-600 hover:bg-black/5 dark:border-white/10 dark:text-neutral-400 dark:hover:bg-white/10"
      }`}
    >
      {label}
    </button>
  );
}

function label(status: LeadStatus): string {
  return status[0].toUpperCase() + status.slice(1);
}
