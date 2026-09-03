"use client";

import { useEffect, useRef, useState } from "react";

import {
  ApiError,
  autocompletePlaces,
  placeDetails,
  type PlaceDetails,
  type PlaceSuggestion,
} from "@/lib/api";

const DEBOUNCE_MS = 300;
const MIN_CHARS = 3;

const field =
  "mt-1.5 w-full rounded-lg border border-black/15 bg-transparent px-3 py-2 text-sm outline-none transition focus:border-neutral-500 dark:border-white/15";

/**
 * Type an address, pick a Google-verified suggestion. Backend-proxied —
 * this never calls Google directly, see `app/api/places.py`'s docstring for
 * why the key stays server-side.
 *
 * A NEW SESSION TOKEN PER SEARCH, CLOSED BY THE PICK. Minted on the first
 * keystroke of a fresh search and reused for every suggestion call plus the
 * one details call that follows a tap — the same billing-session discipline
 * `app/chat/places.py`'s docstring describes for the diner-facing path. A
 * fresh token is minted again after a selection, ready for the next search.
 */
export default function PlacesAutocomplete({
  initialValue = "",
  placeholder,
  biasLat,
  biasLng,
  onSelect,
}: {
  initialValue?: string;
  placeholder?: string;
  biasLat?: number;
  biasLng?: number;
  onSelect: (details: PlaceDetails, suggestion: PlaceSuggestion) => void;
}) {
  const [query, setQuery] = useState(initialValue);
  const [suggestions, setSuggestions] = useState<PlaceSuggestion[]>([]);
  const [open, setOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const token = useRef(crypto.randomUUID());
  const timer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
  const requestId = useRef(0);

  useEffect(() => () => clearTimeout(timer.current), []);

  function onChange(next: string) {
    setQuery(next);
    setProblem(null);
    clearTimeout(timer.current);

    if (next.trim().length < MIN_CHARS) {
      setSuggestions([]);
      setOpen(false);
      return;
    }

    timer.current = setTimeout(async () => {
      const id = ++requestId.current;
      try {
        const { suggestions: found } = await autocompletePlaces(
          next.trim(),
          token.current,
          biasLat !== undefined && biasLng !== undefined
            ? { lat: biasLat, lng: biasLng }
            : undefined,
        );
        if (id !== requestId.current) return; // a newer search already landed
        setSuggestions(found);
        setOpen(true);
      } catch {
        if (id !== requestId.current) return;
        setSuggestions([]);
      }
    }, DEBOUNCE_MS);
  }

  async function pick(suggestion: PlaceSuggestion) {
    setOpen(false);
    setBusy(true);
    setProblem(null);
    try {
      const details = await placeDetails(suggestion.place_id, token.current);
      setQuery(details.formatted_address);
      onSelect(details, suggestion);
      // Closed — the next search is a new billing session.
      token.current = crypto.randomUUID();
    } catch (err) {
      setProblem(
        err instanceof ApiError
          ? err.message
          : "Couldn't look that address up. Try again.",
      );
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="relative">
      <input
        value={query}
        onChange={(event) => onChange(event.target.value)}
        onFocus={() => suggestions.length > 0 && setOpen(true)}
        onBlur={() => setTimeout(() => setOpen(false), 150)}
        placeholder={placeholder ?? "Start typing an address…"}
        className={field}
        autoComplete="off"
      />
      {busy && (
        <span className="absolute right-3 top-1/2 -translate-y-1/2 text-xs text-neutral-500">
          …
        </span>
      )}
      {open && suggestions.length > 0 && (
        <ul className="absolute z-10 mt-1 w-full rounded-lg border border-black/15 bg-white text-sm shadow-lg dark:border-white/15 dark:bg-neutral-900">
          {suggestions.map((s) => (
            <li key={s.place_id}>
              <button
                type="button"
                // onMouseDown, not onClick — fires before the input's onBlur
                // closes the list, so the tap is not lost to its own blur.
                onMouseDown={(event) => {
                  event.preventDefault();
                  pick(s);
                }}
                className="block w-full px-3 py-2 text-left hover:bg-black/5 dark:hover:bg-white/10"
              >
                <span className="font-medium">{s.title}</span>
                {s.subtitle && (
                  <span className="block text-xs text-neutral-500">
                    {s.subtitle}
                  </span>
                )}
              </button>
            </li>
          ))}
        </ul>
      )}
      {problem && (
        <p className="mt-1.5 text-xs text-red-600 dark:text-red-400">
          {problem}
        </p>
      )}
    </div>
  );
}
