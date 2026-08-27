import type { Metadata } from "next";

import AccountPanel from "@/components/AccountPanel";
import { AuthProvider } from "@/components/AuthContext";

export const metadata: Metadata = { title: "Your account · NOKVO Dine" };

/**
 * OUTSIDE BOTH ROUTE GROUPS, and outside their nav bars.
 *
 * `(console)` and `(admin)` each render a shell for one kind of account —
 * six merchant tabs that a staff account gets 409s from, or a staff console a
 * merchant gets 403s from. This page is about the account itself and is
 * reached by both, so it brings only `AuthProvider`: the session, and nothing
 * that assumes which console the visitor belongs to.
 */
export default function AccountPage() {
  return (
    <AuthProvider>
      <AccountPanel />
    </AuthProvider>
  );
}
