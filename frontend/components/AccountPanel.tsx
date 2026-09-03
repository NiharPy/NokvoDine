"use client";

import Link from "next/link";
import { useState } from "react";

import { useAuth } from "@/components/AuthContext";
import MfaCard from "@/components/MfaCard";
import { NokvoLockup } from "@/components/Logo";
import { isStaff, type User } from "@/lib/api";

/**
 * How somebody signs in. Nothing here changes it any more.
 *
 * TWO VERY DIFFERENT SCREENS, BECAUSE THERE ARE TWO KINDS OF ACCOUNT.
 *
 * A restaurant owner has nothing to manage here and is shown nothing to
 * press. Their account is keyed to the WhatsApp number their NOKVO rep
 * recorded; there is no password, and nothing self-serve moves it.
 *
 * README §76. NOKVO STAFF HAVE NOTHING TO MANAGE EITHER, ANY MORE. There used
 * to be a password to set and a Facebook account to link as a fallback —
 * both existed because a password was a real credential worth backing up.
 * Google is the only credential now, provisioned by an ultraadmin and bound
 * automatically on first sign-in (`app/api/auth.py:_google_account_for`);
 * moving it to a new address is `POST /api/ultra/staff/{id}/email`, an
 * ultraadmin's act, not a self-service one — the same reason a restaurant
 * owner cannot move their own WhatsApp number here either. What a staff
 * account still manages ITSELF is the second factor: `<MfaCard />` below.
 *
 * ONE PAGE FOR BOTH CONSOLES, at `/account` rather than inside `(console)` or
 * `(admin)`. It is about the account, not about a restaurant, so it belongs to
 * neither shell: the merchant nav would 409 a staff account on every other
 * tab, and the admin nav would 403 a merchant.
 */
export default function AccountPanel() {
  const { user: initial, signOut } = useAuth();
  const [user] = useState<User>(initial);
  const staff = isStaff(user.role);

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

      {!staff ? (
        // The owner's whole account screen. Deliberately free of controls:
        // there is nothing self-serve to change here.
        <section className="rounded-xl border border-black/10 bg-white p-5 dark:border-white/10 dark:bg-neutral-900">
          <h2 className="text-sm font-semibold uppercase tracking-wide text-neutral-500">
            How you sign in
          </h2>
          <p className="mt-3 text-sm text-neutral-600 dark:text-neutral-400">
            With a one-time code sent to the WhatsApp number your NOKVO rep
            recorded. There is no password, and nothing here to change.
          </p>
          <p className="mt-3 text-sm text-neutral-600 dark:text-neutral-400">
            Need to move your console to a different number? Ask your NOKVO
            rep — they can update it for you.
          </p>
        </section>
      ) : (
        <>
          {/* README §76. Read only. Binding happens automatically on first
              Google sign-in (`app/api/auth.py:_google_account_for`);
              re-pointing an account at a new address is an ultraadmin's act
              in `/ultra`, deliberately out of self-service reach. */}
          <section className="rounded-xl border border-black/10 bg-white p-5 dark:border-white/10 dark:bg-neutral-900">
            <h2 className="text-sm font-semibold uppercase tracking-wide text-neutral-500">
              Google
            </h2>
            {user.google_bound ? (
              <p className="mt-3 text-sm text-neutral-600 dark:text-neutral-400">
                You sign in with Google. It is the only way into this
                account.
              </p>
            ) : (
              <p className="mt-3 text-sm text-neutral-600 dark:text-neutral-400">
                Not signed in with Google yet. Ask an UltraAdmin to provision
                your address if you haven&rsquo;t received one.
              </p>
            )}
            <p className="mt-3 text-sm text-neutral-600 dark:text-neutral-400">
              Need to move your console to a different Google account? Ask an
              UltraAdmin — they can re-point it for you.
            </p>
          </section>

          <div className="mt-6">
            <MfaCard />
          </div>
        </>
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
