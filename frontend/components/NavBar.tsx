"use client";

import Link from "next/link";
import { NokvoLockup } from "@/components/Logo";
import { usePathname } from "next/navigation";
import { useEffect, useRef, useState } from "react";

import FeedbackButton from "@/components/FeedbackButton";
import { useAuth } from "@/components/AuthContext";
import type { User } from "@/lib/api";

/**
 * ⚠️ **GROUPED, NOT SHORTENED.** The obvious fix for a crowded nav is to hide
 * half of it behind a "More" menu, and it is the wrong one here: this is an
 * operator's console, and Delivery and Settings being two clicks away during a
 * lunch rush costs more than the tidiness buys. Every destination stays
 * visible; what changes is that they read as three groups rather than one wall
 * of eight identical pills.
 *
 * The grouping is by WHEN you touch them, which is what a shift actually
 * distinguishes:
 *
 *     run       Orders, Menu, Support      — during service, constantly
 *     grow      Analytics, Marketing       — between services
 *     set up    Delivery, WhatsApp, Settings — rarely, and usually once
 *
 * ⚠️ **AND THE "GROW" PAIR IS PLAN-GATED, WHICH IS A DIFFERENT THING FROM
 * GROUPING.** A restaurant on `basic_1` cannot use either, so showing them is
 * showing two doors that answer 402. They are hidden rather than locked: a
 * permanently disabled control in a working operator's toolbar is something
 * people learn to stop seeing, and the upsell converts better on the plan page
 * than as grey text they pass every day.
 *
 * ⚠️ HIDING IS AN AFFORDANCE, NEVER A BOUNDARY. `campaigns.require_plan` and
 * `analytics.require_analytics` refuse the requests, and would still refuse
 * them if this file were edited in a browser. A tab is not a permission.
 */
/** A feature flag the server computed. ⚠️ THE KEY IS TYPED RATHER THAN A
 *  STRING, so a tab gated on a feature that does not exist is a build error
 *  and not a tab that silently never appears. */
type Gate = keyof NonNullable<User["features"]>;

type NavLink = { href: string; label: string; needs?: Gate };

const GROUPS: NavLink[][] = [
  [
    { href: "/orders", label: "Orders" },
    { href: "/menu", label: "Menu" },
    // "Customer Support" was the longest label in the bar by half, and the
    // word it added said nothing: nobody here supports anyone else.
    { href: "/support", label: "Support" },
  ],
  [
    { href: "/analytics", label: "Analytics", needs: "analytics" },
    { href: "/marketing", label: "Marketing", needs: "marketing" },
  ],
  [
    { href: "/delivery", label: "Delivery" },
    // Ungated: a table QR is part of taking orders, not a plan feature. It sits
    // beside Delivery because both answer "how does the food reach somebody".
    { href: "/tables", label: "Tables" },
    { href: "/whatsapp", label: "WhatsApp" },
    { href: "/settings", label: "Settings" },
  ],
];

export default function NavBar() {
  const pathname = usePathname();
  const { user, signOut } = useAuth();

  // ⚠️ A GROUP THAT EMPTIES DISAPPEARS WITH ITS SEPARATOR. Filtering the links
  // but keeping the group would leave a hairline divider with nothing on either
  // side of it — the sort of stray mark that reads as a rendering bug.
  const groups = GROUPS.map((group) =>
    group.filter((entry) => !entry.needs || user.features?.[entry.needs]),
  ).filter((group) => group.length > 0);
  const [menuOpen, setMenuOpen] = useState(false);
  const menuRef = useRef<HTMLDivElement | null>(null);

  // ⚠️ BOTH WAYS OUT, because a menu that traps somebody is worse than no menu.
  // Escape for the keyboard, a pointer outside for everyone else.
  useEffect(() => {
    if (!menuOpen) return;

    function onKey(event: KeyboardEvent) {
      if (event.key === "Escape") setMenuOpen(false);
    }
    function onPointer(event: MouseEvent) {
      if (!menuRef.current?.contains(event.target as Node)) setMenuOpen(false);
    }

    document.addEventListener("keydown", onKey);
    document.addEventListener("mousedown", onPointer);
    return () => {
      document.removeEventListener("keydown", onKey);
      document.removeEventListener("mousedown", onPointer);
    };
  }, [menuOpen]);

  // Closing on navigation matters: the panel is `absolute`, so without this it
  // would still be sitting over the page the link just loaded.
  useEffect(() => {
    setMenuOpen(false);
  }, [pathname]);

  return (
    <header className="sticky top-0 z-10 border-b border-black/10 bg-white/90 backdrop-blur dark:border-white/10 dark:bg-neutral-950/90">
      <div className="mx-auto flex max-w-6xl items-center gap-4 px-4 py-2.5">
        <Link
          href="/orders"
          aria-label="NOKVO Dine"
          className="shrink-0 opacity-80 transition hover:opacity-100"
        >
          <NokvoLockup style={{ height: 17 }} />
        </Link>

        {/* ⚠️ SCROLLS, NEVER WRAPS. The ragged second row a `flex-wrap` nav
            produces between about 900px and 1200px was most of what read as
            clutter — the bar changed height as you resized and the groups broke
            in arbitrary places. One line that scrolls keeps the rhythm. */}
        <nav
          aria-label="Console"
          className="flex min-w-0 flex-1 items-center gap-1 overflow-x-auto [scrollbar-width:none] [&::-webkit-scrollbar]:hidden"
        >
          {groups.map((group, index) => (
            <div key={index} className="flex items-center gap-1">
              {index > 0 && (
                <span
                  aria-hidden
                  className="mx-1.5 h-4 w-px shrink-0 bg-black/10 dark:bg-white/10"
                />
              )}
              {group.map(({ href, label }) => {
                // startsWith so nested routes keep their parent tab lit.
                const active =
                  pathname === href || pathname.startsWith(`${href}/`);
                return (
                  <Link
                    key={href}
                    href={href}
                    aria-current={active ? "page" : undefined}
                    /* ⚠️ AN UNDERLINE, NOT A FILLED BLOCK. The old active pill
                       was solid black — the heaviest element on the page, for
                       the item you are already looking at. A rule under the
                       word says the same thing and lets the content lead.
                       ⚠️ AND IT SITS INSIDE THE LINK'S OWN BOX. The nav is an
                       `overflow-x-auto` scroll container, and a scroll
                       container CLIPS its children in both axes — CSS computes
                       the other axis to `auto` when one is not `visible`. An
                       underline hung below the link (the obvious way to align
                       it with the header's border) is therefore invisible, on
                       every screen, silently. */
                    className={`relative shrink-0 whitespace-nowrap rounded-md px-2.5 pb-2 pt-1.5 text-sm transition after:absolute after:inset-x-2.5 after:bottom-0.5 after:h-0.5 after:rounded-full after:transition ${
                      active
                        ? "font-medium text-neutral-900 after:bg-neutral-900 dark:text-white dark:after:bg-white"
                        : "text-neutral-500 after:bg-transparent hover:bg-black/[0.04] hover:text-neutral-800 dark:text-neutral-400 dark:hover:bg-white/[0.06] dark:hover:text-neutral-200"
                    }`}
                  >
                    {label}
                  </Link>
                );
              })}
            </div>
          ))}
        </nav>

        <div className="flex shrink-0 items-center gap-1">
          <FeedbackButton />

          {/* ⚠️ ONE CONTROL, NOT THREE. A name that was also a link, beside a
              bordered Sign out button, put two competing weights next to the
              nav for things nobody uses during a shift. */}
          <div className="relative" ref={menuRef}>
            <button
              onClick={() => setMenuOpen((open) => !open)}
              aria-expanded={menuOpen}
              aria-haspopup="menu"
              className="flex items-center gap-1.5 rounded-lg px-2 py-1.5 text-sm text-neutral-600 transition hover:bg-black/[0.04] dark:text-neutral-300 dark:hover:bg-white/[0.06]"
            >
              <span className="grid h-6 w-6 shrink-0 place-items-center rounded-full bg-neutral-900 text-[11px] font-medium text-white dark:bg-white dark:text-neutral-900">
                {user.name.trim().charAt(0).toUpperCase() || "?"}
              </span>
              <span className="hidden max-w-[10rem] truncate sm:inline">
                {user.name}
              </span>
              <svg
                aria-hidden
                viewBox="0 0 12 12"
                className={`h-3 w-3 transition ${menuOpen ? "rotate-180" : ""}`}
              >
                <path
                  d="M2.5 4.5 6 8l3.5-3.5"
                  fill="none"
                  stroke="currentColor"
                  strokeWidth="1.5"
                  strokeLinecap="round"
                  strokeLinejoin="round"
                />
              </svg>
            </button>

            {menuOpen && (
              <div
                role="menu"
                className="absolute right-0 top-full z-20 mt-2 w-48 overflow-hidden rounded-xl border border-black/10 bg-white py-1 shadow-lg dark:border-white/10 dark:bg-neutral-900"
              >
                <Link
                  href="/account"
                  role="menuitem"
                  className="block px-3 py-2 text-sm text-neutral-700 transition hover:bg-black/[0.04] dark:text-neutral-200 dark:hover:bg-white/[0.06]"
                >
                  Account &amp; security
                </Link>
                <button
                  onClick={signOut}
                  role="menuitem"
                  className="block w-full px-3 py-2 text-left text-sm text-neutral-700 transition hover:bg-black/[0.04] dark:text-neutral-200 dark:hover:bg-white/[0.06]"
                >
                  Sign out
                </button>
              </div>
            )}
          </div>
        </div>
      </div>
    </header>
  );
}
