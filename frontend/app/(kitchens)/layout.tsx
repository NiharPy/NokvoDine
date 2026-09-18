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
/**
 * ⚠️ `preload: false`, AND IT REMOVED 358 `<link rel="preload">` TAGS FROM THIS
 * PAGE. Measured on production before the change: `/` shipped **363** font
 * preloads in **150 KB** of HTML, against 5 in 14 KB for `/dine`.
 *
 * The note above about `subsets: ["latin"]` is true about what is DOWNLOADED
 * and wrong about what is PRELOADED, which is the distinction that cost the
 * page its Core Web Vitals. Google serves these two families as hundreds of
 * numbered unicode-range slices — `[0]`, `[1]`, … — rather than as the named
 * subsets the option filters on, so the filter matches nothing and next/font
 * dutifully preloads every slice. 363 preloads do not make fonts arrive
 * sooner; they saturate the connection and push out the LCP resource, and LCP
 * is a ranking input.
 *
 * Dropping the preload does NOT drop the font. Both are still requested by
 * `@font-face` the moment they are used, and `display: "swap"` still governs
 * what shows meanwhile — the trade is a brief flash of the fallback on the
 * display face, against a page that stops fetching a third of a megabyte of
 * kana slices it will never render.
 */
const displayMincho = Zen_Old_Mincho({
  weight: ["400", "600"],
  subsets: ["latin"],
  display: "swap",
  preload: false,
  variable: "--font-zen-mincho",
});

const bodyGothic = Zen_Kaku_Gothic_New({
  weight: ["300", "400", "500"],
  subsets: ["latin"],
  display: "swap",
  preload: false,
  variable: "--font-zen-gothic",
});

const TITLE = "NOKVO Dine | Restaurant Discovery & WhatsApp Ordering";
const DESCRIPTION =
  "Get discovered by nearby diners and take orders on your own WhatsApp number. NOKVO Dine brings restaurant discovery and direct ordering together in Hyderabad.";

/**
 * ⚠️ `alternates.canonical` IS THE ONE LINE THAT STOPS THIS PAGE COMPETING
 * WITH ITSELF. `/` is also reachable as `/partners` (a 307 in
 * `next.config.ts`), and any campaign parameter — `?utm_source=…` — is a
 * distinct URL to a crawler. Without a self-referencing canonical every one of
 * those is a separate candidate splitting the same signals.
 *
 * ⚠️ NO `openGraph.images` HERE ON PURPOSE. `opengraph-image.tsx` in this
 * folder is a file convention: Next generates the `og:image` and
 * `twitter:image` tags from it, at the right absolute url, with width, height
 * and type filled in. Setting `images` by hand here would override the
 * generated tags with worse ones.
 *
 * `max-image-preview: large` is what allows a full-width thumbnail in a result
 * and in Discover; `max-snippet: -1` lifts the cap on how much of the page an
 * answer engine may quote — which is the entire point of doing this for AEO.
 */
export const metadata: Metadata = {
  title: TITLE,
  description: DESCRIPTION,
  alternates: { canonical: "/" },
  keywords: [
    "WhatsApp ordering for restaurants",
    "restaurant WhatsApp bot",
    "take orders on WhatsApp",
    "restaurant ordering system Hyderabad",
    "WhatsApp Business API for restaurants",
    "commission free food ordering",
    "restaurant discovery Hyderabad",
  ],
  openGraph: {
    type: "website",
    url: "/",
    siteName: "NOKVO Dine",
    title: TITLE,
    description: DESCRIPTION,
    locale: "en_IN",
  },
  twitter: { card: "summary_large_image", title: TITLE, description: DESCRIPTION },
  robots: {
    index: true,
    follow: true,
    googleBot: { index: true, follow: true, "max-image-preview": "large", "max-snippet": -1, "max-video-preview": -1 },
  },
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
