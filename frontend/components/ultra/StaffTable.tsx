"use client";

import { useEffect, useState } from "react";

import {
  ApiError,
  createStaff,
  disableStaff,
  grantGrace,
  reprovisionStaff,
  ultraConfig,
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
 * README §76. ONE FIELD CREATES AN ACCOUNT: AN EMAIL. There used to be a
 * username to invent alongside it; the server derives one from the address
 * now, the same way it always derived everything else about who this account
 * is. Nothing is generated, shown once, or read out over a call — Google IS
 * the credential.
 *
 * ⚠️ "CHANGE ADDRESS" IS THE REPAIR A PASSWORD USED TO MAKE UNNECESSARY. With
 * no password anywhere, a staff member whose Workspace address changes has
 * exactly one way back in, and it is this button — `POST
 * .../staff/{id}/email`, the console twin of
 * `python -m app.promote --google-email`.
 */
export default function StaffTable() {
  const [rows, setRows] = useState<Staff[] | null>(null);
  const [domains, setDomains] = useState<string[]>([]);
  const [created, setCreated] = useState<CreatedStaff | null>(null);
  const [googleEmail, setGoogleEmail] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [reprovisioning, setReprovisioning] = useState<number | null>(null);
  const [newAddress, setNewAddress] = useState("");

  async function load() {
    try {
      setRows(await ultraStaff());
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Could not load staff.");
    }
  }

  useEffect(() => {
    load();
    ultraConfig()
      .then((c) => setDomains(c.staff_email_domains))
      .catch(() => {});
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

  // Client-side hint only — the server is the authority on what counts as an
  // allowed domain, and refuses anything this check would have let through.
  function onAllowedDomain(email: string): boolean {
    if (domains.length === 0) return true; // Config not loaded yet; don't block on it.
    const at = email.lastIndexOf("@");
    if (at < 0) return false;
    const domain = email.slice(at + 1).toLowerCase();
    return domains.includes(domain);
  }

  const emailValid =
    /\S+@\S+\.\S+/.test(googleEmail.trim()) && onAllowedDomain(googleEmail.trim());
  const newAddressValid =
    /\S+@\S+\.\S+/.test(newAddress.trim()) && onAllowedDomain(newAddress.trim());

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
            setCreated(await createStaff(googleEmail.trim()));
            setGoogleEmail("");
          });
        }}
        className="flex flex-wrap gap-2"
      >
        <input
          value={googleEmail}
          onChange={(e) => setGoogleEmail(e.target.value)}
          placeholder={
            domains.length
              ? `Their Google (Workspace) email — @${domains.join(", @")}`
              : "Their Google (Workspace) email"
          }
          type="email"
          disabled={busy}
          className="min-w-0 flex-1 rounded-lg border border-black/15 bg-transparent px-3 py-2 text-sm outline-none focus:border-neutral-500 dark:border-white/15"
        />
        <button
          type="submit"
          disabled={busy || !emailValid}
          className="rounded-lg bg-neutral-900 px-4 py-2 text-sm font-medium text-white disabled:opacity-50 dark:bg-white dark:text-neutral-900"
        >
          Create superadmin
        </button>
      </form>
      {googleEmail.trim() && !emailValid && domains.length > 0 && (
        <p className="text-xs text-red-600 dark:text-red-400">
          Must be a valid address on {domains.map((d) => `@${d}`).join(" or ")}.
        </p>
      )}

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
                  {reprovisioning === s.id ? (
                    <form
                      className="mt-2 flex flex-wrap gap-1.5"
                      onSubmit={(e) => {
                        e.preventDefault();
                        run(async () => {
                          await reprovisionStaff(s.id, newAddress.trim());
                          setReprovisioning(null);
                          setNewAddress("");
                        });
                      }}
                    >
                      <input
                        value={newAddress}
                        onChange={(e) => setNewAddress(e.target.value)}
                        placeholder="New address"
                        type="email"
                        autoFocus
                        disabled={busy}
                        className="min-w-0 flex-1 rounded-lg border border-black/15 bg-transparent px-2 py-1 text-xs outline-none focus:border-neutral-500 dark:border-white/15"
                      />
                      <button
                        type="submit"
                        disabled={busy || !newAddressValid}
                        className="rounded border border-black/15 px-2 py-1 text-xs disabled:opacity-50 dark:border-white/15"
                      >
                        Save
                      </button>
                      <button
                        type="button"
                        disabled={busy}
                        onClick={() => {
                          setReprovisioning(null);
                          setNewAddress("");
                        }}
                        className="text-xs text-neutral-500 underline underline-offset-2"
                      >
                        Cancel
                      </button>
                    </form>
                  ) : (
                    <button
                      onClick={() => {
                        setReprovisioning(s.id);
                        setNewAddress("");
                      }}
                      disabled={busy}
                      className="mt-1 block text-xs text-neutral-500 underline underline-offset-2"
                    >
                      Change address
                    </button>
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
