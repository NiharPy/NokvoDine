"use client";

import { useRouter } from "next/navigation";
import { useEffect } from "react";

import { ApiError, isStaff, me } from "@/lib/api";

/**
 * Where a signed-in person lands: a fork into whichever console their role
 * belongs to, or to `/login` if the session is not good.
 *
 * WHICH console is decided here rather than in either layout, because this is
 * the single funnel every sign-in passes through — `AuthForm` pushes to
 * `/home` after both the WhatsApp and the staff-Google paths. Putting the
 * branch in two layouts instead would mean two places for the rule to drift.
 *
 * ⚠️ THIS USED TO BE `/`, AND IT MOVED BECAUSE `/` IS NOW THE MARKETPLACE.
 * There is a signed-out landing page now — `app/(dine)/page.tsx` — and it is
 * the front door of dine.nokvo.org. The fork could not stay at `/` and share
 * it: answering "which console?" means asking the server who you are, and the
 * marketplace is deliberately the one surface that never does. A diner
 * "arriving at /dine has not signed in and must not have to"
 * (`app/core/ratelimit.py`), and a session probe on the busiest public path in
 * the product would buy a redirect for somebody already bookmarked into their
 * console.
 *
 * ⚠️ SO A BOOKMARK OF `/` NOW OPENS THE MARKETPLACE, for owners and staff too.
 * That is the intended consequence of making `/` the front door rather than an
 * oversight — the consoles are reached from `/login`, from here, and from the
 * bookmarks people actually use, which point at `/orders` and
 * `/admin/restaurants` because that is where both NavBars link.
 */
export default function Home() {
  const router = useRouter();

  useEffect(() => {
    let active = true;

    me()
      .then(
        (user) =>
          active &&
          router.replace(
            isStaff(user.role) ? "/admin/restaurants" : "/orders",
          ),
      )
      .catch((err) => {
        if (!active) return;
        // Anything that isn't a clean 401 (backend down, CORS) also belongs at
        // /login — it shows the real error there rather than stranding us here.
        if (err instanceof ApiError) router.replace("/login");
      });

    return () => {
      active = false;
    };
  }, [router]);

  return (
    <main className="flex min-h-full flex-1 items-center justify-center px-4">
      <p className="text-sm text-neutral-500">Loading…</p>
    </main>
  );
}
