"use client";

import Link from "next/link";
import { useEffect, useState } from "react";

import {
  ApiError,
  ultraFeedback,
  updateUltraFeedback,
  type FeedbackPage,
  type FeedbackStatus,
  type RestaurantFeedback,
} from "@/lib/api";

const STATUSES: FeedbackStatus[] = [
  "new",
  "reviewing",
  "planned",
  "done",
  "closed",
];
const PAGE_SIZE = 50;

export default function FeedbackTable() {
  const [page, setPage] = useState<FeedbackPage | null>(null);
  const [status, setStatus] = useState<FeedbackStatus | "all">("all");
  const [offset, setOffset] = useState(0);
  const [busy, setBusy] = useState<number | null>(null);
  const [editing, setEditing] = useState<number | null>(null);
  const [note, setNote] = useState("");
  const [error, setError] = useState<string | null>(null);

  async function load(nextStatus = status, nextOffset = offset) {
    try {
      setPage(
        await ultraFeedback({
          status: nextStatus === "all" ? undefined : nextStatus,
          limit: PAGE_SIZE,
          offset: nextOffset,
        }),
      );
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Could not load feedback.");
    }
  }

  useEffect(() => {
    let live = true;
    ultraFeedback({ limit: PAGE_SIZE })
      .then((result) => {
        if (live) setPage(result);
      })
      .catch((err) => {
        if (live) {
          setError(
            err instanceof ApiError ? err.message : "Could not load feedback.",
          );
        }
      });
    return () => {
      live = false;
    };
  }, []);

  async function update(
    id: number,
    body: { status?: FeedbackStatus; admin_notes?: string | null },
  ) {
    setBusy(id);
    setError(null);
    try {
      await updateUltraFeedback(id, body);
      await load();
      setEditing(null);
      setNote("");
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "That did not work.");
    } finally {
      setBusy(null);
    }
  }

  const rows = page?.feedback ?? [];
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
        <table className="w-full min-w-[72rem] text-sm">
          <thead className="text-left text-xs uppercase tracking-wide text-neutral-500">
            <tr>
              <th className="pb-2 pr-4 font-medium">Restaurant</th>
              <th className="pb-2 pr-4 font-medium">Type</th>
              <th className="pb-2 pr-4 font-medium">Message</th>
              <th className="pb-2 pr-4 font-medium">Status</th>
              <th className="pb-2 pr-4 font-medium">Notes</th>
              <th className="pb-2 font-medium"></th>
            </tr>
          </thead>
          <tbody>
            {rows.map((item) => (
              <FeedbackRow
                key={item.id}
                item={item}
                busy={busy === item.id}
                editing={editing === item.id}
                note={note}
                setNote={setNote}
                onEdit={() => {
                  setEditing(item.id);
                  setNote(item.admin_notes ?? "");
                }}
                onCancel={() => {
                  setEditing(null);
                  setNote("");
                }}
                onUpdate={(body) => update(item.id, body)}
              />
            ))}
          </tbody>
        </table>
        {page && rows.length === 0 && (
          <p className="py-4 text-sm text-neutral-500">No feedback here yet.</p>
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

function FeedbackRow({
  item,
  busy,
  editing,
  note,
  setNote,
  onEdit,
  onCancel,
  onUpdate,
}: {
  item: RestaurantFeedback;
  busy: boolean;
  editing: boolean;
  note: string;
  setNote: (next: string) => void;
  onEdit: () => void;
  onCancel: () => void;
  onUpdate: (body: { status?: FeedbackStatus; admin_notes?: string | null }) => void;
}) {
  return (
    <tr className="border-t border-black/5 align-top dark:border-white/5">
      <td className="py-3 pr-4">
        <Link
          href={`/admin/restaurants/${item.restaurant_id}`}
          className="font-medium underline-offset-2 hover:underline"
        >
          {item.restaurant_name}
        </Link>
        <span className="mt-1 block text-xs text-neutral-500">
          {item.submitted_by} · {new Date(item.created_at).toLocaleString()}
        </span>
        {item.page_path && (
          <span className="mt-1 block max-w-[12rem] truncate text-xs text-neutral-500">
            {item.page_path}
          </span>
        )}
      </td>
      <td className="py-3 pr-4 text-neutral-600 dark:text-neutral-400">
        {item.kind === "feature" ? "Feature" : "Feedback"}
      </td>
      <td className="py-3 pr-4">
        <p className="max-w-md whitespace-pre-wrap text-neutral-800 dark:text-neutral-200">
          {item.message}
        </p>
      </td>
      <td className="py-3 pr-4">
        <select
          value={item.status}
          disabled={busy}
          onChange={(event) =>
            onUpdate({ status: event.target.value as FeedbackStatus })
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
        {editing ? (
          <div className="space-y-2">
            <textarea
              value={note}
              onChange={(event) => setNote(event.target.value)}
              rows={3}
              maxLength={4000}
              disabled={busy}
              className="w-full min-w-[14rem] rounded-lg border border-black/15 bg-transparent px-2 py-1 text-sm dark:border-white/15"
            />
            <div className="flex gap-2">
              <button
                type="button"
                disabled={busy}
                onClick={() => onUpdate({ admin_notes: note.trim() || null })}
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
        ) : item.admin_notes ? (
          <p className="max-w-xs whitespace-pre-wrap text-xs text-neutral-500">
            {item.admin_notes}
          </p>
        ) : (
          <span className="text-xs text-neutral-400">No notes</span>
        )}
        {item.triaged_by && (
          <p className="mt-2 text-xs text-neutral-500">
            {item.triaged_by}
            {item.triaged_at && ` · ${new Date(item.triaged_at).toLocaleString()}`}
          </p>
        )}
      </td>
      <td className="py-3">
        {!editing && (
          <button
            type="button"
            disabled={busy}
            onClick={onEdit}
            className="rounded-lg border border-black/15 px-3 py-1.5 text-xs dark:border-white/15"
          >
            {item.admin_notes ? "Edit note" : "Add note"}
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

function label(status: FeedbackStatus): string {
  if (status === "done") return "Done";
  return status[0].toUpperCase() + status.slice(1);
}
