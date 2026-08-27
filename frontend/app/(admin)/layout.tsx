import type { ReactNode } from "react";

import AdminGate from "@/components/admin/AdminGate";
import AdminNavBar from "@/components/admin/AdminNavBar";
import { AuthProvider } from "@/components/AuthContext";

/**
 * Shell for the staff console.
 *
 * A SIBLING of `(console)`, not nested inside it. Route groups do not share
 * layouts across each other, and that is the point rather than a limitation:
 * `(console)`'s NavBar links to six merchant pages that a staff account —
 * which has no `restaurant_id` — would get 409s from.
 *
 * Files sit at `(admin)/admin/…` so the URL is `/admin/…`, mirroring
 * `/api/admin`. "Am I on a privileged screen" should be answerable from the
 * address bar.
 */
export default function AdminLayout({ children }: { children: ReactNode }) {
  return (
    <AuthProvider>
      <AdminGate>
        <AdminNavBar />
        <div className="mx-auto w-full max-w-6xl flex-1 px-4 py-8">{children}</div>
      </AdminGate>
    </AuthProvider>
  );
}
