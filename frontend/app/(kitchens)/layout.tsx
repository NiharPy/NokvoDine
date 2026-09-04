import type { Metadata, Viewport } from "next";
import { Zen_Kaku_Gothic_New, Zen_Old_Mincho } from "next/font/google";

import Ambient from "@/components/kitchens/Ambient";

/**
 * The room the landing page sits in.
 *
 * ⚠️ A ROUTE GROUP, `(kitchens)`, AND THAT IS WHAT MAKES `/` THIS PAGE. The
 * parentheses contribute nothing to the URL, so this layout wraps `/` and only
 * `/` — the same mechanism `app/dine/` used while the marketplace was the
 * front door, now pointed at the surface that recruits restaurants (§85). It
 * cannot be the root layout: `app/layout.tsx` wraps every route in the
 * product, so a display face and a fixed light field declared up there would
 * be painted across the console, the admin screens, the rider page and the
 * tracker.
 *
 * ⚠️ NOT THE MARKETPLACE'S LAYOUT EITHER, though both are consumer surfaces.
 * `/dine` runs warm because it is selling dinner; this page asks a restaurant
 * owner to move their ordering onto software they have never seen, and it is
 * monochrome for the argument `globals.css` sets out under KITCHENS.
 */

/**
 * Two faces from the same foundry, loaded only on this route.
 *
 * A mincho is a Japanese serif and its stroke contrast comes from a brush, so
 * it carries the register the whole page is built on without being the
 * editorial serif every other landing page reaches for. Pairing it with Zen
 * Kaku Gothic New rather than with an unrelated grotesk means the display and
 * the body face were drawn to the same proportions — the pairing is a family
 * resemblance rather than a contrast that has to be managed.
 *
 * `subsets: ["latin"]` matters more here than usual: these are Japanese
 * families and the full character set is megabytes. next/font self-hosts the
 * latin subset alone, so nothing leaves for Google at request time and the
 * page is not paying for kana it never renders.
 */
const displayMincho = Zen_Old_Mincho({
  weight: ["400", "600"],
  subsets: ["latin"],
  display: "swap",
  variable: "--font-zen-mincho",
});

const bodyGothic = Zen_Kaku_Gothic_New({
  weight: ["300", "400", "500"],
  subsets: ["latin"],
  display: "swap",
  variable: "--font-zen-gothic",
});

export const metadata: Metadata = {
  title: "NOKVO Dine for Kitchens",
  description:
    "Your kitchen, answering on WhatsApp. An AI that knows your menu, your hours and your voice — taking orders on your own number.",
};

export const viewport: Viewport = {
  width: "device-width",
  initialScale: 1,
  viewportFit: "cover",
  themeColor: [
    { media: "(prefers-color-scheme: light)", color: "#fbfbfc" },
    { media: "(prefers-color-scheme: dark)", color: "#111214" },
  ],
};

export default function KitchensLayout({ children }: LayoutProps<"/">) {
  return (
    <div
      className={`${displayMincho.variable} ${bodyGothic.variable} kitchen-sans relative flex min-h-dvh flex-col bg-kitchen-paper text-kitchen-ink`}
    >
      {/* The light field and the grain are fixed, so they stay put while the
          page scrolls past them. `Ambient` is the only client component that
          touches them — it moves the field by a fraction of the scroll. */}
      {/* ⚠️ THE REVEALS ARE HIDDEN BY THE STYLESHEET AND UN-HIDDEN BY AN
          OBSERVER, SO A READER WITH SCRIPTING OFF WOULD OTHERWISE GET A BLANK
          PAGE. `<noscript>` is the only mechanism that resolves this before
          first paint; a class set on mount cannot, because "on mount" is
          exactly what is not happening. */}
      <noscript>
        <style>{`[data-reveal]{opacity:1!important;transform:none!important;filter:none!important}`}</style>
      </noscript>
      <Ambient />
      <div className="relative z-1 flex w-full flex-1 flex-col overflow-x-clip">
        {children}
      </div>
    </div>
  );
}
