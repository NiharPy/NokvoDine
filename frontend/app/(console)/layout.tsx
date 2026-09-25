import type { ReactNode } from "react";

import { AuthProvider } from "@/components/AuthContext";
import BotOffBanner from "@/components/BotOffBanner";
import NavBar from "@/components/NavBar";
import { NewOrderAlert } from "@/components/console/NewOrderAlert";
import { LiveOrdersProvider } from "@/lib/console/useLiveOrders";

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
      <LiveOrdersProvider>
      <NavBar />
      {/* ⚠️ ABOVE EVERYTHING AND ON EVERY CONSOLE PAGE, for the reason the bot
          banner below is: an order that arrives while somebody is editing the
          menu is exactly the one that gets missed. It renders nothing until
          something has actually arrived. */}
      <NewOrderAlert />
      {/* ⚠️ ABOVE THE CONTENT AND BELOW THE NAV, ON EVERY CONSOLE PAGE. A bot
          that has been switched off answers nobody, and twice now that state
          was only discovered when a customer complained days later — see
          §150 and §152. It renders nothing unless the bot is actually off. */}
      <BotOffBanner />
      {/* ⚠️ LESS VERTICAL PADDING ON A PHONE, NOT LESS HORIZONTAL. `py-8` is
          about a third of the visible height above the fold on a handset,
          spent before any content appears; the side gutters are what stop
          text running into the bezel and stay put. */}
      <div className="mx-auto w-full max-w-6xl flex-1 px-4 py-5 sm:py-8">
        {children}
      </div>
      </LiveOrdersProvider>
    </AuthProvider>
  );
}
