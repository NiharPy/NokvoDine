"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";

import { useAuth } from "@/components/AuthContext";
import { isUltraAdmin } from "@/lib/api";
import { NokvoLockup } from "@/components/Logo";

/**
 * The staff shell. Mirrors `NavBar` deliberately — same sticky header, same
 * pill treatment — so a rep who has seen the merchant console is not learning
 * a second interface.
 *
 * What differs is the badge. A console that can edit any restaurant on the
 * platform should say so on every screen; the cost of forgetting which console
 * you are in is a change made to the wrong tenant.
 */
const LINKS = [{ href: "/admin/restaurants", label: "Restaurants" }] as const;

//: Shown only to the tier that can use it. ⚠️ A NAV LINK IS NOT A PERMISSION —
//: `/api/ultra/*` refuses a superadmin at the router, and this only decides
//: whether to draw a link that would otherwise lead to three tables of 403s.
const ULTRA_LINK = { href: "/ultra", label: "UltraAdmin" } as const;

export default function AdminNavBar() {
  const pathname = usePathname();
  const { user, signOut } = useAuth();

  return (
    <header className="sticky top-0 z-10 border-b border-black/10 bg-white/90 backdrop-blur dark:border-white/10 dark:bg-neutral-950/90">
      <div className="mx-auto flex max-w-6xl flex-wrap items-center gap-x-6 gap-y-3 px-4 py-3">
        <Link
          href="/admin/restaurants"
          aria-label="NOKVO Dine staff console"
          className="shrink-0 opacity-80 transition hover:opacity-100"
        >
          <NokvoLockup style={{ height: 17 }} />
        </Link>

        <span className="rounded-full bg-violet-500/10 px-2.5 py-0.5 text-xs font-medium text-violet-700 dark:text-violet-300">
          Staff
        </span>

        <nav className="flex flex-1 flex-wrap items-center gap-1">
          {[...LINKS, ...(isUltraAdmin(user.role) ? [ULTRA_LINK] : [])].map(({ href, label }) => {
            const active = pathname === href || pathname.startsWith(`${href}/`);
            return (
              <Link
                key={href}
                href={href}
                aria-current={active ? "page" : undefined}
                className={`rounded-lg px-3 py-1.5 text-sm transition ${
                  active
                    ? "bg-neutral-900 font-medium text-white dark:bg-white dark:text-neutral-900"
                    : "text-neutral-600 hover:bg-black/5 dark:text-neutral-400 dark:hover:bg-white/5"
                }`}
              >
                {label}
              </Link>
            );
          })}
        </nav>

        <div className="flex items-center gap-3">
          {/* The name is the way into `/account`, which is where a password
              is set and Facebook is linked. A separate nav item would have to
              live in both shells and belongs to neither. */}
          <Link
            href="/account"
            className="text-sm text-neutral-500 underline-offset-4 transition hover:text-neutral-800 hover:underline dark:hover:text-neutral-200"
          >
            {user.name}
          </Link>
          <button
            onClick={signOut}
            className="rounded-lg border border-black/15 px-3 py-1.5 text-sm transition hover:bg-black/5 dark:border-white/15 dark:hover:bg-white/5"
          >
            Sign out
          </button>
        </div>
      </div>
    </header>
  );
}
