"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";

import { isTerminal } from "@/lib/api";
import { useLiveOrders } from "@/lib/console/useLiveOrders";

/**
 * Live work, and finished work, as two places.
 *
 * ⚠️ **TWO ROUTES RATHER THAN TWO PIECES OF STATE, AND THE REASON IS SERVICE.**
 * A tab held in `useState` is a tab a kitchen can be left standing on: somebody
 * checks this morning's takings, puts the tablet down, and the board they come
 * back to is the archive. A reload must always land on the work. `/orders` is
 * the work; the archive is somewhere you go on purpose.
 *
 * `NavBar` lights its active item with `pathname.startsWith(href + "/")`, so
 * `/orders/completed` keeps **Orders** lit with no change there. This is a
 * sub-view, not a section, and it deliberately gets no nav entry of its own.
 *
 * ⚠️ THE COUNTS ARE NOT DECORATION — same argument the phone stage switcher
 * makes for its own: "where is the work" has to be answerable without opening
 * anything. They come from the one poller in the console layout, so the two
 * tabs can never disagree about how many orders exist.
 */
export function OrdersTabs() {
  const pathname = usePathname();
  const { orders } = useLiveOrders();

  const live = (orders ?? []).filter((order) => !isTerminal(order.status)).length;
  const done = (orders ?? []).filter((order) => isTerminal(order.status)).length;

  const tabs = [
    { href: "/orders", label: "Live", count: live },
    { href: "/orders/completed", label: "Completed", count: done },
  ];

  return (
    <div
      role="tablist"
      aria-label="Orders view"
      className="mb-6 flex gap-1 border-b border-black/10 dark:border-white/10"
    >
      {tabs.map((tab) => {
        const active = pathname === tab.href;
        return (
          <Link
            key={tab.href}
            href={tab.href}
            role="tab"
            aria-selected={active}
            className={`-mb-px flex items-center gap-2 border-b-2 px-3 py-2.5 text-sm font-medium transition ${
              active
                ? "border-neutral-900 dark:border-white"
                : "border-transparent text-neutral-500 hover:text-neutral-800 dark:hover:text-neutral-200"
            }`}
          >
            {tab.label}
            {/* `orders === null` is the first load. A zero there would be a
                claim, and "no orders" is not something we know yet. */}
            {orders !== null && (
              <span
                className={`rounded-full px-1.5 text-xs tabular-nums ${
                  active
                    ? "bg-black/[0.06] dark:bg-white/[0.12]"
                    : "bg-black/5 dark:bg-white/10"
                }`}
              >
                {tab.count}
              </span>
            )}
          </Link>
        );
      })}
    </div>
  );
}
