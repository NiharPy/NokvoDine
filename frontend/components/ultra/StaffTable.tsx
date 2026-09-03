"use client";

import { useEffect, useState } from "react";

import {
  ApiError,
  createStaff,
  disableStaff,
  grantGrace,
  ultraStaff,
  type CreatedStaff,
  type Staff,
} from "@/lib/api";

/**
 * Every account that can operate the platform, and whether it is protected.
 *
 * ⚠️ THE MFA COLUMN IS THE POINT OF THE TABLE. An account on a grace window
 * signs in with no second factor until the window closes — that is a real
 * weakening, accepted because the alternative locked people out, and it belongs
 * where somebody sees it rather than a click away.
 *
 * README §74. NO TEMPORARY PASSWORD ANY MORE. A new staff account is
 * provisioned by the Google email an ultraadmin types here — nothing is
 * generated, shown once, or read out over a call. The "Google" column exists
 * for the identical reason the MFA one does: a row provisioned but never
 * signed into is a state somebody should see at a glance, not discover.
 */
export default function StaffTable() {
  const [rows, setRows] = useState<Staff[] | null>(null);
  const [created, setCreated] = useState<CreatedStaff | null>(null);
  const [name, setName] = useState("");
  const [googleEmail, setGoogleEmail] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function load() {
    try {
      setRows(await ultraStaff());
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Could not load staff.");
    }
  }

  useEffect(() => {
    load();
  }, []);

  async function run(fn: () => Promise<unknown>) {
    setBusy(true);
    setError(null);
    try {
      await fn();
      await load();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "That did not work.");
    } finally {
      setBusy(false);
    }
  }

  const emailValid = /\S+@\S+\.\S+/.test(googleEmail.trim());

  return (
    <div className="space-y-5">
      {created && (
        <section className="rounded-xl border border-amber-500/40 bg-amber-50 p-5 dark:bg-amber-950/25">
          <h2 className="text-sm font-semibold text-amber-900 dark:text-amber-200">
            {created.staff.name} created
          </h2>
          <p className="mt-2 text-sm text-amber-900 dark:text-amber-100">
            Provisioned for{" "}
            <code className="rounded bg-white/70 px-2 py-1 font-mono text-sm dark:bg-black/30">
              {created.staff.google_email}
            </code>
            . They sign in with &ldquo;Continue with Google&rdquo; using that
            address — nothing to read out, nothing to type in for them.
          </p>
          <p className="mt-2 text-xs text-amber-800 dark:text-amber-300">
            They should sign in and set up an authenticator before{" "}
            {new Date(created.mfa_grace_ends_at).toLocaleDateString()} — after
            that, no second factor means no sign-in.
          </p>
          <button
            onClick={() => setCreated(null)}
            className="mt-3 text-xs underline underline-offset-2"
          >
            Done
          </button>
        </section>
      )}

      <form
        onSubmit={(e) => {
          e.preventDefault();
          run(async () => {
            setCreated(await createStaff(name.trim(), googleEmail.trim()));
            setName("");
            setGoogleEmail("");
          });
        }}
        className="flex flex-wrap gap-2"
      >
        <input
          value={name}
          onChange={(e) => setName(e.target.value)}
          placeholder="New superadmin's username"
          disabled={busy}
          className="min-w-0 flex-1 rounded-lg border border-black/15 bg-transparent px-3 py-2 text-sm outline-none focus:border-neutral-500 dark:border-white/15"
        />
        <input
          value={googleEmail}
          onChange={(e) => setGoogleEmail(e.target.value)}
          placeholder="Their Google (Workspace) email"
          type="email"
          disabled={busy}
          className="min-w-0 flex-1 rounded-lg border border-black/15 bg-transparent px-3 py-2 text-sm outline-none focus:border-neutral-500 dark:border-white/15"
        />
        <button
          type="submit"
          disabled={busy || name.trim().length < 3 || !emailValid}
          className="rounded-lg bg-neutral-900 px-4 py-2 text-sm font-medium text-white disabled:opacity-50 dark:bg-white dark:text-neutral-900"
        >
          Create superadmin
        </button>
      </form>

      {error && <p className="text-sm text-red-600 dark:text-red-400">{error}</p>}

      <div className="overflow-x-auto">
        <table className="w-full min-w-[48rem] text-sm">
          <thead className="text-left text-xs uppercase tracking-wide text-neutral-500">
            <tr>
              <th className="pb-2 pr-4 font-medium">Account</th>
              <th className="pb-2 pr-4 font-medium">Role</th>
              <th className="pb-2 pr-4 font-medium">Google</th>
              <th className="pb-2 pr-4 font-medium">Second factor</th>
              <th className="pb-2 font-medium"></th>
            </tr>
          </thead>
          <tbody>
            {rows?.map((s) => (
              <tr
                key={s.id}
                className="border-t border-black/5 dark:border-white/5"
              >
                <td className="py-2.5 pr-4 font-medium">{s.name}</td>
                <td className="py-2.5 pr-4 text-neutral-600 dark:text-neutral-400">
                  {s.role}
                </td>
                <td className="py-2.5 pr-4">
                  {s.google_bound ? (
                    <span className="text-green-700 dark:text-green-400">
                      ✓ signed in
                    </span>
                  ) : s.google_email ? (
                    <span className="text-amber-700 dark:text-amber-400">
                      ⚠ provisioned, not yet signed in
                    </span>
                  ) : (
                    <span className="text-red-600 dark:text-red-400">
                      ✗ not provisioned
                    </span>
                  )}
                </td>
                <td className="py-2.5 pr-4">
                  {s.mfa_enrolled ? (
                    <span className="text-green-700 dark:text-green-400">
                      ✓ enrolled · {s.recovery_codes_left} codes left
                    </span>
                  ) : s.mfa_grace_ends_at &&
                    new Date(s.mfa_grace_ends_at) > new Date() ? (
                    <span className="text-amber-700 dark:text-amber-400">
                      ⚠ no second factor until{" "}
                      {new Date(s.mfa_grace_ends_at).toLocaleDateString()}
                    </span>
                  ) : (
                    <span className="text-red-600 dark:text-red-400">
                      ✗ cannot sign in
                    </span>
                  )}
                </td>
                <td className="py-2.5 text-right whitespace-nowrap">
                  {!s.mfa_enrolled && (
                    <button
                      onClick={() => run(() => grantGrace(s.id, 14))}
                      disabled={busy}
                      className="mr-3 text-xs underline underline-offset-2"
                    >
                      Open a window
                    </button>
                  )}
                  <button
                    onClick={() => run(() => disableStaff(s.id))}
                    disabled={busy}
                    className="text-xs text-red-600 underline underline-offset-2 dark:text-red-400"
                  >
                    Disable
                  </button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
        {rows?.length === 0 && (
          <p className="py-4 text-sm text-neutral-500">No staff accounts.</p>
        )}
      </div>
    </div>
  );
}
