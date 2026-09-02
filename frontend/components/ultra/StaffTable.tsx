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
 * signs in with a PASSWORD ALONE until the window closes — that is a real
 * weakening, accepted because the alternative locked people out, and it belongs
 * where somebody sees it rather than a click away.
 */
export default function StaffTable() {
  const [rows, setRows] = useState<Staff[] | null>(null);
  const [created, setCreated] = useState<CreatedStaff | null>(null);
  const [name, setName] = useState("");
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

  return (
    <div className="space-y-5">
      {created && (
        <section className="rounded-xl border border-amber-500/40 bg-amber-50 p-5 dark:bg-amber-950/25">
          <h2 className="text-sm font-semibold text-amber-900 dark:text-amber-200">
            {created.staff.name} created — read this out now
          </h2>
          <p className="mt-2 text-sm text-amber-900 dark:text-amber-100">
            Temporary password:{" "}
            <code className="rounded bg-white/70 px-2 py-1 font-mono text-sm dark:bg-black/30">
              {created.temporary_password}
            </code>
          </p>
          {/* ⚠️ SHOWN ONCE. It is stored only as a hash — there is no screen
              that can show it again, which is the same rule the recovery codes
              follow and for the same reason. */}
          <p className="mt-2 text-xs text-amber-800 dark:text-amber-300">
            This is the only time it is shown. They should change it and set up
            an authenticator before{" "}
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
            setCreated(await createStaff(name.trim()));
            setName("");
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
        <button
          type="submit"
          disabled={busy || name.trim().length < 3}
          className="rounded-lg bg-neutral-900 px-4 py-2 text-sm font-medium text-white disabled:opacity-50 dark:bg-white dark:text-neutral-900"
        >
          Create superadmin
        </button>
      </form>

      {error && <p className="text-sm text-red-600 dark:text-red-400">{error}</p>}

      <div className="overflow-x-auto">
        <table className="w-full min-w-[42rem] text-sm">
          <thead className="text-left text-xs uppercase tracking-wide text-neutral-500">
            <tr>
              <th className="pb-2 pr-4 font-medium">Account</th>
              <th className="pb-2 pr-4 font-medium">Role</th>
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
                  {s.mfa_enrolled ? (
                    <span className="text-green-700 dark:text-green-400">
                      ✓ enrolled · {s.recovery_codes_left} codes left
                    </span>
                  ) : s.mfa_grace_ends_at &&
                    new Date(s.mfa_grace_ends_at) > new Date() ? (
                    <span className="text-amber-700 dark:text-amber-400">
                      ⚠ password only until{" "}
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
