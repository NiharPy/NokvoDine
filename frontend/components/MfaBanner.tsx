"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import { useEffect, useState } from "react";

import { isStaff, mfaStatus, type MfaStatus, type Role } from "@/lib/api";

/**
 * "Set up your authenticator before the window closes."
 *
 * ⚠️ THE GRACE WINDOW IS A DEADLINE NOBODY IS TOLD ABOUT. A staff account that
 * has not enrolled signs in on Google ALONE until `mfa_grace_ends_at`, and then
 * `mfa.gate` returns `blocked` — not a prompt, not a degraded session, a refused
 * sign-in (`app/core/mfa.py`). The only place that ever mentioned this was
 * `<MfaCard />` on `/account`, a page a staff member has no daily reason to
 * open. So the warning arrived exactly when it was useless: after the lockout,
 * from the account that can no longer sign in to fix it.
 *
 * The live case is why this exists rather than being a nicety:
 * `officialnokvo@nokvo.org` is the SOLE ultraadmin, holds no MFA credential,
 * and its window closes 2026-09-17. Nothing on any screen it visits says so.
 *
 * ⚠️ IT RENDERS FROM `status.required`, NOT FROM THE ROLE. `isStaff` below only
 * decides whether to ASK — owners are out of scope for MFA entirely
 * (`ENFORCED_ROLES`), and firing a request per page for an answer that is always
 * `required: false` is the cost `AuthProvider` exists to avoid. What is drawn
 * is whatever the server says, so the rule stays in one place: the backend.
 *
 * ⚠️ NOT ON `/account`, because that is where the control is. A banner whose
 * only action is a link to the page you are already reading is noise, and
 * `<MfaCard />` there says the same thing with a button under it.
 *
 * NOT DISMISSIBLE, on purpose. It ends when the enrolment does — dismissal
 * would let the one person who must act make the reminder disappear while the
 * deadline it names keeps running.
 */

const DAY_MS = 24 * 60 * 60 * 1000;

export default function MfaBanner({ role }: { role: Role }) {
  const pathname = usePathname();
  const [status, setStatus] = useState<MfaStatus | null>(null);
  const staff = isStaff(role);

  useEffect(() => {
    if (!staff) return;

    let live = true;
    mfaStatus()
      .then((s) => live && setStatus(s))
      // A secondary notice never becomes the page's problem. If this call
      // fails the console still works, and `AuthProvider` has already said
      // whatever needed saying about a lapsed session.
      .catch(() => undefined);

    return () => {
      live = false;
    };
  }, [staff]);

  if (!status?.required || status.enrolled) return null;
  if (pathname === "/account") return null;

  const ends = status.grace_ends_at ? new Date(status.grace_ends_at) : null;
  const open = ends !== null && ends.getTime() > Date.now();

  const on = ends?.toLocaleDateString(undefined, {
    day: "numeric",
    month: "long",
  });

  // ⚠️ `Math.ceil`, SO THE LAST DAY IS NEVER REPORTED AS ZERO. A window with
  // four hours left is "less than a day", not "0 days" — which reads as
  // already expired to the one person who still has time to act.
  const left = ends
    ? Math.ceil((ends.getTime() - Date.now()) / DAY_MS)
    : 0;

  return (
    <div
      role="status"
      className={
        open
          ? "border-b border-amber-500/30 bg-amber-500/10 text-amber-900 dark:text-amber-200"
          : "border-b border-red-500/30 bg-red-500/10 text-red-800 dark:text-red-200"
      }
    >
      <div className="mx-auto flex max-w-6xl flex-wrap items-center gap-x-4 gap-y-1.5 px-4 py-2.5 text-sm">
        <p className="flex-1">
          <strong className="font-semibold">
            {open
              ? `Set up two-factor authentication — ${
                  left <= 1 ? "less than a day" : `${left} days`
                } left`
              : "Two-factor authentication is overdue"}
          </strong>{" "}
          <span className="opacity-90">
            {open ? (
              <>
                Google alone is signing you in. On {on} that stops, and this
                account will not be able to sign in until an authenticator is
                set up.
              </>
            ) : (
              <>
                {on
                  ? `The window closed on ${on}.`
                  : "This account has no window open."}{" "}
                The next sign-in will be refused until an authenticator is set
                up.
              </>
            )}
          </span>
        </p>

        <Link
          href="/account"
          className="shrink-0 rounded-lg border border-current/30 px-3 py-1.5 text-sm font-medium transition hover:bg-black/5 dark:hover:bg-white/10"
        >
          Set it up
        </Link>
      </div>
    </div>
  );
}
