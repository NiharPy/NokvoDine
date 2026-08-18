"use client";

import { useState } from "react";

import type { MenuCategory } from "@/lib/api";

/**
 * Control strip for one menu section: rename in place, reorder, delete, add.
 *
 * Delete is enabled even when the section has items — the server refuses with
 * a 409 naming the count, and showing that message teaches the rule better
 * than a silently disabled button.
 */
export default function SectionHeader({
  category,
  isFirst,
  isLast,
  busy,
  onRename,
  onMove,
  onDelete,
  onAddItem,
}: {
  category: MenuCategory;
  isFirst: boolean;
  isLast: boolean;
  busy: boolean;
  onRename: (title: string) => void;
  onMove: (direction: "up" | "down") => void;
  onDelete: () => void;
  onAddItem: () => void;
}) {
  const [editing, setEditing] = useState(false);
  const [title, setTitle] = useState(category.title);

  function commit() {
    const next = title.trim();
    if (next && next !== category.title) onRename(next);
    else setTitle(category.title);
    setEditing(false);
  }

  const iconButton =
    "rounded-lg border border-black/15 px-2 py-1 text-xs leading-none transition hover:bg-black/5 disabled:cursor-not-allowed disabled:opacity-30 dark:border-white/15 dark:hover:bg-white/5";

  return (
    <div className="mb-3 flex flex-wrap items-center gap-2">
      {editing ? (
        <input
          value={title}
          onChange={(e) => setTitle(e.target.value)}
          onBlur={commit}
          onKeyDown={(e) => {
            if (e.key === "Enter") commit();
            if (e.key === "Escape") {
              setTitle(category.title);
              setEditing(false);
            }
          }}
          autoFocus
          maxLength={80}
          aria-label="Section name"
          className="rounded-lg border border-black/15 bg-transparent px-2 py-1 text-sm font-semibold uppercase tracking-wide outline-none focus:border-neutral-500 dark:border-white/15"
        />
      ) : (
        <button
          onClick={() => setEditing(true)}
          title="Rename section"
          className="rounded px-1 text-sm font-semibold uppercase tracking-wide text-neutral-500 transition hover:text-neutral-900 dark:hover:text-neutral-100"
        >
          {category.title}
        </button>
      )}

      <span className="text-xs text-neutral-400">{category.items.length}</span>

      <span className="flex-1" />

      <button
        onClick={() => onMove("up")}
        disabled={isFirst || busy}
        aria-label={`Move ${category.title} up`}
        title="Move up"
        className={iconButton}
      >
        ↑
      </button>
      <button
        onClick={() => onMove("down")}
        disabled={isLast || busy}
        aria-label={`Move ${category.title} down`}
        title="Move down"
        className={iconButton}
      >
        ↓
      </button>
      <button
        onClick={onDelete}
        disabled={busy}
        aria-label={`Delete ${category.title}`}
        className="rounded-lg px-2 py-1 text-xs text-red-600 transition hover:bg-red-500/10 disabled:opacity-40"
      >
        Delete
      </button>
      <button
        onClick={onAddItem}
        className="rounded-lg border border-black/15 px-2.5 py-1 text-xs transition hover:bg-black/5 dark:border-white/15 dark:hover:bg-white/5"
      >
        Add item
      </button>
    </div>
  );
}
