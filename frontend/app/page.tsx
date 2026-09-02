"use client";

import { useRouter } from "next/navigation";
import { useEffect } from "react";

import { ApiError, isStaff, me } from "@/lib/api";

/**
 * Entry point. There is no signed-out landing page yet, so `/` is purely a
 * fork: into a console if the session is good, to /login if it isn't.
 *
 * WHICH console is decided here rather than in either layout, because this is
 * the single funnel every sign-in passes through — `AuthForm` pushes to `/`
 * after both the Facebook and the staff-password paths. Putting the branch in
 * two layouts instead would mean two places for the rule to drift.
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
