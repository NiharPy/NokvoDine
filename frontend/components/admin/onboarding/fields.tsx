"use client";

import type { ReactNode } from "react";

/**
 * The inputs every onboarding step is built from.
 *
 * ⚠️ EXTRACTED SO SEVEN SCREENS CANNOT DRIFT. The same three Tailwind strings
 * were repeated at every field in the old single form; across seven files that
 * becomes seven slightly different forms, and the rep notices before anybody
 * else does. Same classes as `RestaurantForm`, deliberately — the edit page
 * still uses it, and the two must look like one product.
 */

const input =
  "mt-1.5 w-full rounded-lg border border-black/15 bg-transparent px-3 py-2 text-sm outline-none transition focus:border-neutral-500 dark:border-white/15";
const labelText = "block text-sm font-medium";

export function Hint({ children }: { children: ReactNode }) {
  return (
    <span className="mt-1.5 block text-xs text-neutral-500">{children}</span>
  );
}

export function Text({
  label,
  value,
  onChange,
  placeholder,
  hint,
  mono,
  upper,
  numeric,
  autoFocus,
  wide,
}: {
  label: string;
  value: string;
  onChange: (next: string) => void;
  placeholder?: string;
  hint?: ReactNode;
  /** Monospace, for a value read character by character off a card or a URL. */
  mono?: boolean;
  /** ⚠️ SEPARATE FROM `mono`, BECAUSE THEY DISAGREE ON THE SLUG. A PAN and a
   *  GSTIN are monospace AND upper-case; the slug is monospace and must stay
   *  lower-case — it is a URL and the server lower-cases it anyway, so
   *  upper-casing it on screen shows the rep a value that is not what gets
   *  saved. Folding the two into one prop displayed the slug placeholder as
   *  "RESTAURANT". */
  upper?: boolean;
  numeric?: boolean;
  autoFocus?: boolean;
  wide?: boolean;
}) {
  return (
    <label className={`${labelText} ${wide ? "sm:col-span-2" : ""}`}>
      {label}
      <input
        autoFocus={autoFocus}
        value={value}
        onChange={(event) => onChange(event.target.value)}
        placeholder={placeholder}
        spellCheck={mono ? false : undefined}
        inputMode={numeric ? "numeric" : undefined}
        className={`${input} ${mono ? "font-mono" : ""} ${
          upper ? "uppercase placeholder:normal-case" : ""
        } ${numeric ? "tabular-nums" : ""}`}
      />
      {hint && <Hint>{hint}</Hint>}
    </label>
  );
}

export function Time({
  label,
  value,
  onChange,
  hint,
}: {
  label: string;
  value: string;
  onChange: (next: string) => void;
  hint?: ReactNode;
}) {
  return (
    <label className={labelText}>
      {label}
      <input
        type="time"
        value={value}
        onChange={(event) => onChange(event.target.value)}
        className={`${input} tabular-nums`}
      />
      {hint && <Hint>{hint}</Hint>}
    </label>
  );
}

/**
 * One choice out of a few, as cards rather than a `<select>`.
 *
 * Used where the options need explaining — the delivery mode is three
 * sentences about who pays for what, and a dropdown showing three short labels
 * would hide the only part that matters.
 */
export function Choice<T extends string>({
  label,
  value,
  onChange,
  options,
}: {
  label: string;
  value: T;
  onChange: (next: T) => void;
  options: { value: T; title: string; detail: string }[];
}) {
  return (
    <fieldset className="sm:col-span-2">
      <legend className={labelText}>{label}</legend>
      <div className="mt-2 space-y-2">
        {options.map((option) => {
          const selected = option.value === value;
          return (
            <label
              key={option.value}
              className={`flex cursor-pointer gap-3 rounded-lg border p-3 transition ${
                selected
                  ? "border-neutral-900 bg-black/[0.03] dark:border-white dark:bg-white/5"
                  : "border-black/10 hover:bg-black/[0.02] dark:border-white/10 dark:hover:bg-white/5"
              }`}
            >
              <input
                type="radio"
                checked={selected}
                onChange={() => onChange(option.value)}
                className="mt-0.5"
              />
              <span className="min-w-0">
                <span className="block text-sm font-medium">{option.title}</span>
                <span className="mt-0.5 block text-xs text-neutral-500">
                  {option.detail}
                </span>
              </span>
            </label>
          );
        })}
      </div>
    </fieldset>
  );
}

/** The two-column grid every step's fields sit in. */
export function Fields({ children }: { children: ReactNode }) {
  return <div className="grid gap-5 sm:grid-cols-2">{children}</div>;
}
