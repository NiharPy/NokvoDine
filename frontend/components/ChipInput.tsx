"use client";

import { useState } from "react";

/**
 * Editor for a list of short labels — ingredients, tags.
 *
 * Enter or comma commits; Backspace on an empty field removes the last chip.
 * Values are lowercased to match what the API stores, so the chips shown are
 * exactly what will be saved rather than a prettier version of it.
 */
export default function ChipInput({
  label,
  values,
  onChange,
  placeholder,
  suggestions = [],
  max = 20,
}: {
  label: string;
  values: string[];
  onChange: (next: string[]) => void;
  placeholder?: string;
  suggestions?: string[];
  max?: number;
}) {
  const [draft, setDraft] = useState("");

  function commit(raw: string) {
    const value = raw.trim().toLowerCase().replace(/\s+/g, " ");
    if (!value || values.includes(value) || values.length >= max) {
      setDraft("");
      return;
    }
    onChange([...values, value]);
    setDraft("");
  }

  function onKeyDown(event: React.KeyboardEvent<HTMLInputElement>) {
    if (event.key === "Enter" || event.key === ",") {
      // Enter would otherwise submit the surrounding form mid-edit.
      event.preventDefault();
      commit(draft);
    } else if (event.key === "Backspace" && !draft && values.length) {
      onChange(values.slice(0, -1));
    }
  }

  const unused = suggestions.filter((s) => !values.includes(s)).slice(0, 6);

  return (
    <div>
      <label className="block text-sm font-medium">
        {label}
        <span className="ml-2 text-xs font-normal text-neutral-500">
          {values.length}/{max}
        </span>
      </label>

      <div className="mt-1.5 flex flex-wrap gap-1.5 rounded-lg border border-black/15 p-2 focus-within:border-neutral-500 dark:border-white/15">
        {values.map((value) => (
          <span
            key={value}
            className="inline-flex items-center gap-1 rounded-full bg-black/5 py-0.5 pl-2.5 pr-1 text-xs dark:bg-white/10"
          >
            {value}
            <button
              type="button"
              onClick={() => onChange(values.filter((v) => v !== value))}
              aria-label={`Remove ${value}`}
              className="flex h-4 w-4 items-center justify-center rounded-full text-neutral-500 transition hover:bg-black/10 hover:text-neutral-900 dark:hover:bg-white/20 dark:hover:text-white"
            >
              ×
            </button>
          </span>
        ))}

        <input
          value={draft}
          onChange={(e) => setDraft(e.target.value)}
          onKeyDown={onKeyDown}
          onBlur={() => commit(draft)}
          placeholder={values.length ? "" : placeholder}
          disabled={values.length >= max}
          className="min-w-28 flex-1 bg-transparent px-1 text-sm outline-none disabled:opacity-50"
        />
      </div>

      {unused.length > 0 && values.length < max && (
        <div className="mt-1.5 flex flex-wrap gap-1">
          {unused.map((s) => (
            <button
              key={s}
              type="button"
              onClick={() => commit(s)}
              className="rounded-full border border-dashed border-black/20 px-2 py-0.5 text-xs text-neutral-500 transition hover:border-solid hover:text-neutral-900 dark:border-white/20 dark:hover:text-white"
            >
              + {s}
            </button>
          ))}
        </div>
      )}
    </div>
  );
}
