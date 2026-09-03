"use client";

import { useEffect, useState } from "react";

import {
  ApiError,
  mfaConfirm,
  mfaEnrol,
  mfaStatus,
  type MfaEnrolment,
  type MfaStatus,
} from "@/lib/api";

/**
 * Set up the second factor, from the browser the person is already in.
 *
 * ⚠️ THIS EXISTS BECAUSE THE GRACE WINDOW WOULD OTHERWISE BE A DEAD END. Staff
 * sign-in requires an authenticator code; an account that has not enrolled gets
 * a bounded window — Google alone, no second factor — instead of being locked
 * out. That window is only humane if enrolling is something the person can
 * actually DO — and until this component, enrolment was a terminal command
 * needing database credentials. A banner saying "enrol now" pointing at that
 * is not a way out.
 *
 * ⚠️ THE SECRET AND THE RECOVERY CODES ARE SHOWN EXACTLY ONCE. The secret is
 * encrypted at rest and the codes are hashed, so this screen is the only moment
 * either exists in a readable form. Navigating away loses them, which is why
 * the confirm step is on the same screen rather than a page later.
 */
export default function MfaCard() {
  const [status, setStatus] = useState<MfaStatus | null>(null);
  const [fresh, setFresh] = useState<MfaEnrolment | null>(null);
  const [code, setCode] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [kept, setKept] = useState(false);

  useEffect(() => {
    let live = true;
    mfaStatus()
      .then((s) => live && setStatus(s))
      .catch(() => live && setStatus(null));
    return () => {
      live = false;
    };
  }, []);

  // Owners have no second factor to manage, and a card explaining a control
  // that does not apply to you is worse than no card.
  if (!status?.required) return null;

  const graceEnds = status.grace_ends_at ? new Date(status.grace_ends_at) : null;
  const graceOpen = graceEnds !== null && graceEnds.getTime() > Date.now();

  async function start() {
    setBusy(true);
    setError(null);
    try {
      setFresh(await mfaEnrol());
      setKept(false);
    } catch (err) {
      setError(
        err instanceof ApiError ? err.message : "Could not start enrolment.",
      );
    } finally {
      setBusy(false);
    }
  }

  async function confirm(event: React.FormEvent) {
    event.preventDefault();
    setBusy(true);
    setError(null);
    try {
      setStatus(await mfaConfirm(code.trim()));
      setFresh(null);
      setCode("");
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "That code did not work.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <section className="rounded-xl border border-black/10 p-5 dark:border-white/10">
      <h2 className="text-sm font-semibold">Two-factor authentication</h2>

      {status.enrolled && !fresh && (
        <p className="mt-2 text-sm text-neutral-600 dark:text-neutral-400">
          Active. {status.recovery_codes_left} recovery code
          {status.recovery_codes_left === 1 ? "" : "s"} left.
        </p>
      )}

      {/* ⚠️ THE WARNING IS PROPORTIONAL TO THE RISK, AND THE RISK IS REAL: until
          this person enrols, Google ALONE — no second factor — reaches the
          staff console. */}
      {!status.enrolled && graceOpen && !fresh && (
        <div className="mt-3 rounded-lg border border-amber-500/40 bg-amber-50 p-3 text-sm dark:bg-amber-950/30">
          <p className="font-medium text-amber-900 dark:text-amber-200">
            Google alone is signing you in — no second factor yet.
          </p>
          <p className="mt-1 text-amber-800 dark:text-amber-300">
            That stops on{" "}
            {graceEnds!.toLocaleDateString(undefined, {
              day: "numeric",
              month: "long",
            })}
            . Set up an authenticator before then, or you will not be able to
            sign in.
          </p>
        </div>
      )}

      {!status.enrolled && !graceOpen && !fresh && (
        <p className="mt-2 text-sm text-neutral-600 dark:text-neutral-400">
          Required for this account. Set it up now.
        </p>
      )}

      {fresh && (
        <div className="mt-4 space-y-4">
          <div>
            <p className="text-sm">
              Scan this with any authenticator app, or type the key in by hand.
            </p>
            <div className="mt-3 flex flex-col gap-3 sm:flex-row sm:items-start">
              {/* Rendered from the URI by the app's own QR endpoint would need a
                  server round trip; an <img> to an external chart service would
                  send the SECRET to a third party. So the key is shown as text
                  and the URI as a link the phone can open directly. */}
              <a
                href={fresh.uri}
                className="rounded-lg border border-black/15 px-3 py-2 text-sm dark:border-white/15"
              >
                Open in authenticator app
              </a>
              <code className="rounded-lg bg-black/5 px-3 py-2 font-mono text-xs break-all dark:bg-white/10">
                {fresh.secret}
              </code>
            </div>
          </div>

          <div className="rounded-lg border border-black/10 p-3 dark:border-white/10">
            <p className="text-sm font-medium">Recovery codes</p>
            <p className="mt-1 text-xs text-neutral-600 dark:text-neutral-400">
              Each works once. This is the only time they are shown — store them
              somewhere that is not this computer.
            </p>
            <ul className="mt-2 grid grid-cols-2 gap-1 font-mono text-xs">
              {fresh.recovery_codes.map((c) => (
                <li key={c}>{c}</li>
              ))}
            </ul>
            <label className="mt-3 flex items-center gap-2 text-xs">
              <input
                type="checkbox"
                checked={kept}
                onChange={(e) => setKept(e.target.checked)}
              />
              I have saved these somewhere safe
            </label>
          </div>

          <form onSubmit={confirm}>
            <label htmlFor="mfa-confirm" className="block text-sm font-medium">
              Enter a code to finish
            </label>
            <input
              id="mfa-confirm"
              type="text"
              inputMode="numeric"
              autoComplete="one-time-code"
              value={code}
              onChange={(e) => setCode(e.target.value)}
              disabled={busy}
              className="mt-1.5 w-full rounded-lg border border-black/15 bg-transparent px-3 py-2 text-sm outline-none focus:border-neutral-500 dark:border-white/15"
            />
            <p className="mt-2 text-xs text-neutral-500">
              {/* ⚠️ SAYING WHY, because "we wrote a row" and "you hold a working
                  authenticator" are different facts, and only the second one is
                  worth having. A mistyped scan otherwise looks perfectly fine
                  until the day it does not. */}
              Nothing is switched on until a code from your app is accepted.
            </p>
            <button
              type="submit"
              disabled={busy || !kept || !code.trim()}
              className="mt-3 rounded-lg bg-neutral-900 px-4 py-2 text-sm font-medium text-white disabled:opacity-60 dark:bg-white dark:text-neutral-900"
            >
              {busy ? "Checking…" : "Turn on"}
            </button>
          </form>
        </div>
      )}

      {!fresh && (
        <button
          onClick={start}
          disabled={busy}
          className="mt-4 rounded-lg border border-black/15 px-4 py-2 text-sm font-medium disabled:opacity-60 dark:border-white/15"
        >
          {busy
            ? "Working…"
            : status.enrolled
              ? "Replace authenticator"
              : "Set up authenticator"}
        </button>
      )}

      {/* ⚠️ REPLACING IS DESTRUCTIVE AND SAYS SO. It invalidates the working
          authenticator and every unused recovery code — the person doing it on
          a hunch would otherwise lock themselves out mid-click. */}
      {status.enrolled && !fresh && (
        <p className="mt-2 text-xs text-neutral-500">
          Replacing invalidates your current authenticator and all unused
          recovery codes.
        </p>
      )}

      {error && (
        <p className="mt-3 text-sm text-red-600 dark:text-red-400">{error}</p>
      )}
    </section>
  );
}
