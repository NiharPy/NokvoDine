"use client";

import Link from "next/link";
import { NokvoLockup } from "@/components/Logo";
import { usePathname } from "next/navigation";

import FeedbackButton from "@/components/FeedbackButton";
import { useAuth } from "@/components/AuthContext";

const LINKS = [
  { href: "/orders", label: "Orders" },
  { href: "/menu", label: "Menu" },
  { href: "/delivery", label: "Delivery" },
  { href: "/support", label: "Customer Support" },
  { href: "/analytics", label: "Analytics" },
  { href: "/whatsapp", label: "WhatsApp" },
  { href: "/marketing", label: "Marketing" },
  { href: "/settings", label: "Settings" },
] as const;

export default function NavBar() {
  const pathname = usePathname();
  const { user, signOut } = useAuth();

  return (
    <header className="sticky top-0 z-10 border-b border-black/10 bg-white/90 backdrop-blur dark:border-white/10 dark:bg-neutral-950/90">
      <div className="mx-auto flex max-w-6xl flex-wrap items-center gap-x-6 gap-y-3 px-4 py-3">
        <Link
          href="/orders"
          aria-label="NOKVO Dine"
          className="shrink-0 opacity-80 transition hover:opacity-100"
        >
          <NokvoLockup style={{ height: 17 }} />
        </Link>

        <nav className="flex flex-1 flex-wrap items-center gap-1">
          {LINKS.map(({ href, label }) => {
            // startsWith so nested routes keep their parent tab lit.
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
          <FeedbackButton />
          {/* The name is the way into `/account`, which is where the second
              factor is managed. A separate nav item would have to live in
              both shells and belongs to neither. */}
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
