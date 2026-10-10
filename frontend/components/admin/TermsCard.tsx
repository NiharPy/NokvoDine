"use client";

import { useState } from "react";

import { ApiError, resendTerms, type TermsLink } from "@/lib/api";

/**
 * Sending the owner a fresh link to accept the agreement (README §208).
 *
 * ⚠️ **THE KITCHEN IS SHUT UNTIL THEY DO, AND THE LINK LASTS 24 HOURS.**
 * `golive.ready_to_open` takes acceptance AND payment, so a restaurant whose
 * link died is paid for, connected and permanently closed. Until this card
 * existed the only remedy was SQL — `terms_api.mint` was called from the create
 * route and nowhere else, so the plaintext existed for exactly one response and
 * a rep who closed the tab had lost it.
 *
 * ⚠️ **THE PLAINTEXT CANNOT BE LOOKED UP, WHICH IS WHY THIS MINTS A NEW ONE.**
 * `TermsAcceptance.token_hash` holds a fingerprint by design — a stolen
 * database must not open somebody's agreement — so "show me the link again" is
 * not a thing the server can answer. Sending a new one is the only shape.
 *
 * ⚠️ **AND IT SAYS WHAT PRESSING IT COSTS BEFORE IT IS PRESSED.** A new link
 * replaces the old one, so a second rep pressing this while the owner is
 * mid-signature breaks that signature. `TableCard` makes the same argument
 * about naming a consequence before the tap.
 *
 * ⚠️ **THE REP DOES NOT OPEN IT.** The whole design of `app/api/terms.py` is
 * that the counterparty agrees rather than NOKVO's employee asserting they did
 * — so this renders the link to copy or show, never as an anchor to click.
 */
export default function TermsCard({ restaurantId }: { restaurantId: number }) {
  const [link, setLink] = useState<TermsLink | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  return (
    <section className="rounded-xl border border-amber-500/30 bg-amber-500/5 p-5">
      <h2 className="text-sm font-semibold uppercase tracking-wide text-amber-700 dark:text-amber-300">
        Terms acceptance
      </h2>
      <p className="mt-2 max-w-prose text-sm text-neutral-700 dark:text-neutral-300">
        The kitchen cannot take an order until the owner accepts the agreement
        on <strong>their own phone</strong>. The link from onboarding lasts 24
        hours; send a new one if it has run out.
      </p>
      {/* The consequence, before the tap. */}
      <p className="mt-1.5 text-xs text-neutral-500">
        A new link replaces the old one — if the owner is part-way through
        accepting, it will stop working.
      </p>

      <button
        disabled={busy}
        onClick={() => {
          void (async () => {
            setBusy(true);
            setError(null);
            try {
              setLink(await resendTerms(restaurantId));
            } catch (err) {
              setError(
                err instanceof ApiError
                  ? err.message
                  : "Could not send a new link.",
              );
            } finally {
              setBusy(false);
            }
          })();
        }}
        className="mt-3 rounded-lg border border-amber-700/30 px-3 py-1.5 text-sm font-medium text-amber-900 disabled:opacity-60 dark:text-amber-100"
      >
        {busy ? "Sending…" : "Send a new link"}
      </button>

      {link && (
        <div className="mt-3">
          <div className="flex flex-wrap items-center gap-2">
            {/* ⚠️ `code`, NOT AN ANCHOR. A rep must not be able to open this by
                accident — the record is worth nothing if NOKVO's own employee
                is the one who accepted. */}
            <code className="min-w-0 flex-1 truncate rounded-lg bg-white/70 px-3 py-2 font-mono text-xs dark:bg-black/30">
              {link.terms_url}
            </code>
            <button
              onClick={() => navigator.clipboard?.writeText(link.terms_url)}
              className="rounded-lg border border-amber-700/30 px-3 py-2 text-sm font-medium text-amber-900 dark:text-amber-100"
            >
              Copy
            </button>
          </div>
          <p className="mt-2 text-xs text-amber-800 dark:text-amber-300">
            Send it to the owner or let them scan it — do not open it yourself.
            It expires {new Date(link.expires_at).toLocaleString()}.
          </p>
        </div>
      )}

      {error && (
        <p role="alert" className="mt-2 text-sm text-red-700 dark:text-red-300">
          {error}
        </p>
      )}
    </section>
  );
}
