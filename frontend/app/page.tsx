"use client";

import { useRouter } from "next/navigation";
import { useEffect } from "react";

import { ApiError, me } from "@/lib/api";

/**
 * Entry point. There is no signed-out landing page yet, so `/` is purely a
 * fork: into the console if the session is good, to /login if it isn't.
 */
export default function Home() {
  const router = useRouter();

  useEffect(() => {
    let active = true;

    me()
      .then(() => active && router.replace("/orders"))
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
