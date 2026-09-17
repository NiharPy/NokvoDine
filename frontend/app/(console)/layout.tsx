import type { ReactNode } from "react";

import { AuthProvider } from "@/components/AuthContext";
import NavBar from "@/components/NavBar";

/**
 * Shell for every signed-in page.
 *
 * `(console)` is a route group, so it adds nothing to the URL — the pages
 * inside it are /orders, /menu, /support, /analytics and /marketing.
 *
 * Typed plainly rather than with Next's generated `LayoutProps<T>`: that helper
 * takes a single route, and this layout deliberately spans five.
 */
export default function ConsoleLayout({ children }: { children: ReactNode }) {
  return (
    <AuthProvider>
      <NavBar />
      {/* ⚠️ LESS VERTICAL PADDING ON A PHONE, NOT LESS HORIZONTAL. `py-8` is
          about a third of the visible height above the fold on a handset,
          spent before any content appears; the side gutters are what stop
          text running into the bezel and stay put. */}
      <div className="mx-auto w-full max-w-6xl flex-1 px-4 py-5 sm:py-8">
        {children}
      </div>
    </AuthProvider>
  );
}
