"use client";

import Link from "next/link";
import { useEffect, useState } from "react";

import { useAuth } from "@/components/AuthContext";
import MfaCard from "@/components/MfaCard";
import FacebookButton from "@/components/FacebookButton";
import { NokvoLockup } from "@/components/Logo";
import {
  ApiError,
  getGoogleConfig,
  isStaff,
  linkFacebook,
  setPassword,
  unlinkFacebook,
  type User,
} from "@/lib/api";

/**
 * How somebody signs in, and how they change it.
 *
 * TWO VERY DIFFERENT SCREENS, BECAUSE THERE ARE TWO KINDS OF ACCOUNT.
 *
 * A restaurant owner has nothing to manage here and is shown nothing to press.
 * Their account is keyed to the Facebook identity they proved during Embedded
 * Signup; they cannot set a password (`login` refuses one), and unlinking
 * Facebook would leave them with no way in at all. The server draws the same
 * line — every mutation below answers 403 for a non-staff account — so this is
 * not a UI convention holding the rule up.
 *
 * NOKVO staff get the controls, and for them the linking one earns its place.
 * A rep whose account was created with a password and then promoted by
 * `python -m app.promote` would otherwise click "Continue with Facebook" and
 * be refused as an unknown identity. Linking is how an existing staff account
 * gains the second way in.
 *
 * ONE PAGE FOR BOTH CONSOLES, at `/account` rather than inside `(console)` or
 * `(admin)`. It is about the account, not about a restaurant, so it belongs to
 * neither shell: the merchant nav would 409 a staff account on every other
 * tab, and the admin nav would 403 a merchant.
 *
 * The local copy of the user is deliberate. Every route here answers with the
 * updated row, so the screen can move on its own without a refetch —
 * `AuthContext` reads once per mount by design and is shared with pages that
 * would pay for a subscription they never use.
 */
export default function AccountPanel() {
  const { user: initial, signOut } = useAuth();
  const [user, setUser] = useState<User>(initial);
  const staff = isStaff(user.role);
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const [note, setNote] = useState<string | null>(null);
  // README §74. Only meaningful for staff; fetched regardless because it's
  // public and cheap, same as `GoogleButton` already does on the login page.
  const [staffGoogleOnly, setStaffGoogleOnly] = useState(false);

  useEffect(() => {
    let active = true;
    getGoogleConfig()
      .then((c) => active && setStaffGoogleOnly(c.staff_google_only))
      .catch(() => {});
    return () => {
      active = false;
    };
  }, []);

  async function run(action: () => Promise<User>, success: string) {
    setBusy(true);
    setProblem(null);
    setNote(null);
    try {
      setUser(await action());
      setNote(success);
    } catch (err) {
      setProblem(
        err instanceof ApiError ? err.message : "That didn't work. Try again.",
      );
    } finally {
      setBusy(false);
    }
  }

  return (
    <main className="mx-auto w-full max-w-lg flex-1 px-4 py-12">
      <div className="mb-8 text-center">
        <NokvoLockup className="mx-auto" style={{ height: 20 }} />
        <h1 className="mt-3 text-2xl font-semibold tracking-tight">Your account</h1>
        <p className="mt-1 text-sm text-neutral-500">
          Signed in as <strong>{user.name}</strong>
          {staff && " · NOKVO staff"}
        </p>
      </div>

      {problem && (
        <p
          role="alert"
          className="mb-5 rounded-lg border border-red-500/30 bg-red-500/10 px-3 py-2 text-sm text-red-700 dark:text-red-300"
        >
          {problem}
        </p>
      )}

      {note && (
        <p className="mb-5 rounded-lg border border-emerald-500/30 bg-emerald-500/10 px-3 py-2 text-sm text-emerald-700 dark:text-emerald-300">
          {note}
        </p>
      )}

      {!staff ? (
        // The owner's whole account screen. Deliberately free of controls:
        // every one of them would be refused, and a disabled button that can
        // never become enabled is worse than an explanation.
        <section className="rounded-xl border border-black/10 bg-white p-5 dark:border-white/10 dark:bg-neutral-900">
          <h2 className="text-sm font-semibold uppercase tracking-wide text-neutral-500">
            How you sign in
          </h2>
          <p className="mt-3 text-sm text-neutral-600 dark:text-neutral-400">
            With the Facebook account you used when your WhatsApp was connected.
            There is no password to set, and nothing here to change.
          </p>
          <p className="mt-3 text-sm text-neutral-600 dark:text-neutral-400">
            Need to move your console to a different Facebook account? Ask your
            NOKVO rep — they can reconnect it for you.
          </p>
        </section>
      ) : (
      <>
      {/* README §74. Read only — no link/unlink pair the way Facebook has
          one. Binding happens automatically on first Google sign-in
          (`app/api/auth.py:_google_account_for`); rebinding is
          `python -m app.promote --google-email`, deliberately out of band. */}
      <section className="rounded-xl border border-black/10 bg-white p-5 dark:border-white/10 dark:bg-neutral-900">
        <h2 className="text-sm font-semibold uppercase tracking-wide text-neutral-500">
          Google
        </h2>
        {user.google_bound ? (
          <p className="mt-3 text-sm text-neutral-600 dark:text-neutral-400">
            You sign in with Google.
          </p>
        ) : (
          <p className="mt-3 text-sm text-neutral-600 dark:text-neutral-400">
            Not signed in with Google yet. Ask an UltraAdmin to provision your
            address if you haven&rsquo;t received one.
          </p>
        )}
        <p className="mt-3 text-sm text-neutral-600 dark:text-neutral-400">
          Need to move your console to a different Google account? Ask an
          UltraAdmin — they can rebind it for you.
        </p>
      </section>

      <section className="mt-5 rounded-xl border border-black/10 bg-white p-5 dark:border-white/10 dark:bg-neutral-900">
        <h2 className="text-sm font-semibold uppercase tracking-wide text-neutral-500">
          Facebook
        </h2>

        {user.facebook_linked ? (
          <>
            <p className="mt-3 text-sm text-neutral-600 dark:text-neutral-400">
              You can sign in with Facebook. This account keeps whatever access
              it already had — linking never grants any.
            </p>
            <button
              onClick={() =>
                run(unlinkFacebook, "Facebook is no longer linked to this account.")
              }
              disabled={busy || !user.has_password}
              className="mt-4 rounded-lg border border-black/15 px-3 py-1.5 text-sm transition hover:bg-black/5 disabled:opacity-50 dark:border-white/15 dark:hover:bg-white/5"
            >
              Unlink Facebook
            </button>
            {!user.has_password && (
              // The server refuses this too. Saying so before the click is
              // the difference between a disabled button and a mystery.
              <p className="mt-2 text-xs text-neutral-500">
                Set a password below first — Facebook is currently the only way
                into this account.
              </p>
            )}
          </>
        ) : (
          <>
            <p className="mb-4 mt-3 text-sm text-neutral-600 dark:text-neutral-400">
              Link your Facebook account to sign in with it next time. Your role
              and restaurant stay exactly as they are.
            </p>
            <FacebookButton
              label="Link Facebook"
              disabled={busy}
              onCode={(code) =>
                run(() => linkFacebook(code), "Facebook is linked to this account.")
              }
            />
          </>
        )}
      </section>
      </>
      )}

      {/* README §74. Once staff sign in with Google only, a password card
          would offer to change a credential the server never checks again —
          more confusing than useful, so it stops rendering the moment the
          switch flips. */}
      {staff && !staffGoogleOnly && (
        <PasswordSection
          user={user}
          busy={busy}
          onSubmit={(current, next) =>
            run(
              () => setPassword(next, current),
              user.has_password ? "Password changed." : "Password set.",
            )
          }
        />
      )}

      {/* Directly under the password, because it is the other half of the same
          credential — and because somebody who just came here to change their
          password is exactly the person who should see this. */}
      {staff && (
        <div className="mt-6">
          <MfaCard />
        </div>
      )}

      <div className="mt-8 flex items-center justify-between text-sm">
        <Link
          href={staff ? "/admin/restaurants" : "/orders"}
          className="text-neutral-500 underline underline-offset-4"
        >
          Back to the console
        </Link>
        <button onClick={signOut} className="text-neutral-500 underline underline-offset-4">
          Sign out
        </button>
      </div>
    </main>
  );
}

function PasswordSection({
  user,
  busy,
  onSubmit,
}: {
  user: User;
  busy: boolean;
  onSubmit: (current: string | undefined, next: string) => Promise<void>;
}) {
  const [current, setCurrent] = useState("");
  const [next, setNext] = useState("");

  // Mirrors the Pydantic rule. The server is still the authority.
  const tooShort = next.length > 0 && next.length < 8;

  return (
    <section className="mt-5 rounded-xl border border-black/10 bg-white p-5 dark:border-white/10 dark:bg-neutral-900">
      <h2 className="text-sm font-semibold uppercase tracking-wide text-neutral-500">
        Password
      </h2>

      <form
        className="mt-3"
        onSubmit={async (event) => {
          event.preventDefault();
          if (tooShort || !next) return;
          await onSubmit(user.has_password ? current : undefined, next);
          setCurrent("");
          setNext("");
        }}
      >
        {user.has_password ? (
          <>
            <label htmlFor="current" className="block text-sm font-medium">
              Current password
            </label>
            <input
              id="current"
              type="password"
              value={current}
              onChange={(e) => setCurrent(e.target.value)}
              autoComplete="current-password"
              disabled={busy}
              className="mb-4 mt-1.5 w-full rounded-lg border border-black/15 bg-transparent px-3 py-2 text-sm outline-none transition focus:border-neutral-500 focus:ring-2 focus:ring-neutral-500/20 disabled:opacity-60 dark:border-white/15"
            />
          </>
        ) : (
          <p className="mb-4 text-sm text-neutral-600 dark:text-neutral-400">
            This account has no password yet — you sign in with Facebook. Set
            one to have a second way in.
          </p>
        )}

        <label htmlFor="next" className="block text-sm font-medium">
          {user.has_password ? "New password" : "Password"}
        </label>
        <input
          id="next"
          type="password"
          value={next}
          onChange={(e) => setNext(e.target.value)}
          autoComplete="new-password"
          disabled={busy}
          className="mt-1.5 w-full rounded-lg border border-black/15 bg-transparent px-3 py-2 text-sm outline-none transition focus:border-neutral-500 focus:ring-2 focus:ring-neutral-500/20 disabled:opacity-60 dark:border-white/15"
        />
        <p className="mt-1.5 text-xs text-neutral-500">At least 8 characters.</p>

        <button
          type="submit"
          disabled={busy || !next || tooShort || (user.has_password && !current)}
          className="mt-4 rounded-lg bg-neutral-900 px-4 py-2 text-sm font-medium text-white transition hover:bg-neutral-700 disabled:opacity-50 dark:bg-white dark:text-neutral-900 dark:hover:bg-neutral-200"
        >
          {user.has_password ? "Change password" : "Set password"}
        </button>
      </form>
    </section>
  );
}
