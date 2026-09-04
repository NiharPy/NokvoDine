"use client";

import { useRouter } from "next/navigation";
import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useState,
  type ReactNode,
} from "react";

import MfaBanner from "@/components/MfaBanner";
import { ApiError, logout as apiLogout, me, type User } from "@/lib/api";

/**
 * Shared session for the console.
 *
 * Calls /api/auth/me exactly once and hands the result to every page, so five
 * routes don't each fire their own identical request on navigation.
 *
 * This is a convenience gate, not a security boundary — it decides what to
 * render, never what is allowed. FastAPI authorises every request regardless.
 */

type AuthState = {
  user: User;
  signOut: () => Promise<void>;
};

const AuthContext = createContext<AuthState | null>(null);

export function useAuth(): AuthState {
  const ctx = useContext(AuthContext);
  if (!ctx) throw new Error("useAuth must be used inside <AuthProvider>");
  return ctx;
}

export function AuthProvider({ children }: { children: ReactNode }) {
  const router = useRouter();
  const [user, setUser] = useState<User | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let active = true;

    me()
      .then((u) => active && setUser(u))
      .catch((err) => {
        if (!active) return;
        if (err instanceof ApiError && err.status === 401) {
          router.replace("/login");
        } else {
          setError(
            err instanceof ApiError ? err.message : "Could not load your session.",
          );
        }
      });

    return () => {
      active = false;
    };
  }, [router]);

  const signOut = useCallback(async () => {
    await apiLogout().catch(() => {});
    router.replace("/login");
  }, [router]);

  if (error) {
    return (
      <div className="flex min-h-full flex-1 items-center justify-center px-4">
        <p
          role="alert"
          className="max-w-sm rounded-lg border border-red-500/30 bg-red-500/10 px-4 py-3 text-sm text-red-700 dark:text-red-300"
        >
          {error}
        </p>
      </div>
    );
  }

  // Redirecting is also this state, so it stays deliberately quiet.
  if (!user) {
    return (
      <div className="flex min-h-full flex-1 items-center justify-center px-4">
        <p className="text-sm text-neutral-500">Loading…</p>
      </div>
    );
  }

  // ⚠️ THE BANNER HANGS HERE RATHER THAN IN THE TWO LAYOUTS, for the reason
  // `app/page.tsx` gives about the console fork: a rule copied into `(console)`
  // and `(admin)` is a rule with two places to drift, and this one would have
  // needed `/account`'s provider as a third. Every signed-in page passes
  // through here, so it renders above all of them — including above each
  // shell's sticky nav — and `<MfaBanner />` itself decides where it is
  // pointless.
  //
  // It takes `role` as a prop instead of calling `useAuth`, which would be an
  // import cycle through this file for one field it can simply be handed.
  return (
    <AuthContext.Provider value={{ user, signOut }}>
      <MfaBanner role={user.role} />
      {children}
    </AuthContext.Provider>
  );
}
