"use client";

import { useRouter } from "next/navigation";
import { useEffect, type ReactNode } from "react";

import { useAuth } from "@/components/AuthContext";
import { isStaff } from "@/lib/api";

/**
 * Renders the staff console only for staff.
 *
 * A CONVENIENCE GATE, NOT A SECURITY BOUNDARY — the same thing `AuthContext`
 * says about itself, and it matters more here. This decides what to draw.
 * FastAPI decides what is allowed: `/api/admin/*` sits behind a router-level
 * superadmin dependency, and a test walks the assembled app to prove no route
 * escaped it. Deleting this file would leak nothing; it would only make the
 * console ugly for someone who is going to get 403s anyway.
 *
 * The role check lives here rather than in `AuthProvider` because that
 * provider is shared with `(console)`, where every merchant page would pay for
 * a check that never concerns it.
 */
export default function AdminGate({ children }: { children: ReactNode }) {
  const { user } = useAuth();
  const router = useRouter();
  const allowed = isStaff(user.role);

  useEffect(() => {
    if (!allowed) router.replace("/orders");
  }, [allowed, router]);

  if (!allowed) {
    // Deliberately quiet, matching `AuthProvider`'s redirecting state — a
    // "you are not allowed" screen for somebody about to be redirected is a
    // flash of an accusation.
    return (
      <div className="flex min-h-full flex-1 items-center justify-center px-4">
        <p className="text-sm text-neutral-500">Loading…</p>
      </div>
    );
  }

  return <>{children}</>;
}
