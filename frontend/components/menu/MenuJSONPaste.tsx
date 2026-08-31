"use client";

import { useState } from "react";

import {
  ApiError,
  importMenuJSON,
  type MenuJSONResult,
} from "@/lib/api";

/**
 * A whole menu, pasted.
 *
 * ONE COMPONENT, TWO CONSOLES — the same arrangement as `MenuImport`, and for
 * the same reason: a rep uses it during onboarding, an owner uses it later when
 * the menu changes, and only the base path differs.
 *
 * NO REVIEW STEP, UNLIKE THE PDF IMPORT BESIDE IT. That one stages an
 * extractor's guesses and makes the wrongness cheap to find, because a machine
 * read the menu. Here a person typed the JSON, so a review screen would be the
 * same list they just pasted. What replaces it is the backend's three rules
 * (a duplicate is skipped and named, an implausible price is refused, one
 * transaction) plus the two things this screen does:
 *
 *   - the JSON is parsed HERE first, so a missing comma is a caret position
 *     rather than a round trip and a 422;
 *   - the result names every dish it skipped, so "3 skipped" is an answer
 *     rather than the start of an investigation.
 */

type Props = {
  /** `MERCHANT_MENU_JSON`, or `staffMenuJSON(restaurantId)`. */
  base: string;
  /** Called after anything was added, so the page behind can refresh. */
  onImported?: (result: MenuJSONResult) => void;
};

const EXAMPLE = `[
  {
    "name": "Paneer Butter Masala",
    "category": "Main Course",
    "price": 340,
    "veg": true,
    "spice": "mild",
    "description": "Cottage cheese in a tomato and cashew gravy.",
    "tags": ["creamy", "rich"],
    "ingredients": ["paneer", "tomato", "cream"]
  },
  {
    "name": "Butter Naan",
    "category": "Breads",
    "price": 80
  }
]`;

export default function MenuJSONPaste({ base, onImported }: Props) {
  const [open, setOpen] = useState(false);
  const [text, setText] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [result, setResult] = useState<MenuJSONResult | null>(null);

  async function submit() {
    setError(null);
    setResult(null);

    let parsed: unknown;
    try {
      parsed = JSON.parse(text);
    } catch (err) {
      // ⚠️ THE BROWSER'S OWN MESSAGE, not a friendlier one of our own. It names
      // the position — "Unexpected token } in JSON at position 412" — which is
      // the single most useful thing anybody staring at a wall of pasted JSON
      // can be told, and no rewording of it beats that.
      setError(
        err instanceof Error
          ? `That isn't valid JSON. ${err.message}`
          : "That isn't valid JSON.",
      );
      return;
    }

    setBusy(true);
    try {
      const next = await importMenuJSON(base, parsed);
      setResult(next);
      // Cleared only on a real import. A paste that added nothing stays in the
      // box, because the operator is about to edit it and try again.
      if (next.added > 0) {
        setText("");
        onImported?.(next);
      }
    } catch (err) {
      setError(
        err instanceof ApiError
          ? err.message
          : "That menu could not be imported.",
      );
    } finally {
      setBusy(false);
    }
  }

  if (!open) {
    return (
      <button
        onClick={() => setOpen(true)}
        className="text-sm text-neutral-600 underline underline-offset-4 hover:text-neutral-900 dark:text-neutral-400 dark:hover:text-neutral-100"
      >
        Paste a menu as JSON
      </button>
    );
  }

  return (
    <section className="rounded-xl border border-black/10 bg-white p-5 dark:border-white/10 dark:bg-neutral-900">
      <div className="mb-3 flex items-baseline justify-between gap-4">
        <div>
          <h3 className="text-sm font-semibold">Paste a menu as JSON</h3>
          <p className="mt-1 text-sm text-neutral-500">
            Every dish that isn&rsquo;t on the menu yet is added in one go.
            Anything already there is left exactly as it is.
          </p>
        </div>
        <button
          onClick={() => setOpen(false)}
          disabled={busy}
          className="shrink-0 text-sm text-neutral-500 underline underline-offset-4 disabled:opacity-50"
        >
          Close
        </button>
      </div>

      <textarea
        value={text}
        onChange={(e) => setText(e.target.value)}
        disabled={busy}
        rows={12}
        spellCheck={false}
        placeholder={EXAMPLE}
        aria-label="Menu JSON"
        className="w-full rounded-lg border border-black/15 bg-neutral-50 p-3 font-mono text-[12px] leading-relaxed focus:border-neutral-500 focus:outline-none disabled:opacity-60 dark:border-white/15 dark:bg-neutral-950"
      />

      <p className="mt-2 text-xs text-neutral-500">
        {/* ⚠️ SAID OUT LOUD, because this is the one boundary in the product
            where money is not in paise, and somebody who has seen the API will
            reasonably assume otherwise. The backend refuses anything over
            &#8377;10,000 for exactly this mistake, but a caught error is worse
            than one that never happens. */}
        <strong className="font-medium">Prices are in rupees</strong> &mdash;
        write <code className="font-mono">340</code> for &#8377;340.{" "}
        <code className="font-mono">name</code> and{" "}
        <code className="font-mono">price</code> are required; everything else
        has a sensible default. Spice must be one of{" "}
        <code className="font-mono">none</code>,{" "}
        <code className="font-mono">mild</code>,{" "}
        <code className="font-mono">medium</code> or{" "}
        <code className="font-mono">hot</code>.
      </p>

      <div className="mt-3 flex items-center gap-3">
        <button
          onClick={submit}
          disabled={busy || !text.trim()}
          className="rounded-lg bg-neutral-900 px-4 py-2 text-sm font-medium text-white transition hover:bg-neutral-700 disabled:opacity-50 dark:bg-white dark:text-neutral-900 dark:hover:bg-neutral-200"
        >
          {busy ? "Adding…" : "Add these dishes"}
        </button>
        {!text.trim() && (
          <button
            onClick={() => setText(EXAMPLE)}
            className="text-sm text-neutral-500 underline underline-offset-4"
          >
            Fill in an example
          </button>
        )}
      </div>

      {error && (
        <p
          role="alert"
          className="mt-3 rounded-lg border border-red-500/30 bg-red-500/10 px-3 py-2 text-sm text-red-700 dark:text-red-300"
        >
          {error}
        </p>
      )}

      {result && <Result result={result} />}
    </section>
  );
}

function Result({ result }: { result: MenuJSONResult }) {
  const nothing = result.added === 0 && result.skipped === 0;

  return (
    <div
      role="status"
      className="mt-3 rounded-lg border border-black/10 bg-neutral-50 px-3 py-2 text-sm dark:border-white/10 dark:bg-neutral-950"
    >
      {nothing ? (
        <p className="text-neutral-500">That menu was empty.</p>
      ) : (
        <p>
          <strong className="font-medium">
            {result.added} {result.added === 1 ? "dish" : "dishes"} added
          </strong>
          {result.categories_created > 0 &&
            ` in ${result.categories_created} new ${
              result.categories_created === 1 ? "section" : "sections"
            }`}
          {result.skipped > 0 && `, ${result.skipped} skipped`}.
        </p>
      )}

      {/* ⚠️ NAMED, NOT COUNTED. "2 skipped" on a forty-dish paste sends
          somebody comparing two lists by eye; the names end that in a glance,
          and the reason says whether it was the menu or the paste. */}
      {result.skipped_items.length > 0 && (
        <ul className="mt-2 space-y-0.5 text-neutral-500">
          {result.skipped_items.map((skipped) => (
            <li key={skipped.name}>
              {skipped.name} &mdash; {skipped.reason}
            </li>
          ))}
          {result.skipped > result.skipped_items.length && (
            <li className="text-neutral-400">
              &hellip; and {result.skipped - result.skipped_items.length} more
            </li>
          )}
        </ul>
      )}
    </div>
  );
}
