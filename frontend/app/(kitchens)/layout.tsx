import type { Metadata, Viewport } from "next";
import { Zen_Kaku_Gothic_New } from "next/font/google";

import BrandSpinner from "@/components/BrandSpinner";
import BrandLoader from "@/components/kitchens/BrandLoader";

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
 * One face, loaded only on this route.
 *
 * ⚠️ THIS USED TO BE TWO, AND LOSING THE SECOND ONE IS THE BIGGEST SINGLE
 * CHANGE IN THE REDESIGN (§247). The display face was Zen Old Mincho — a
 * Japanese brush serif, paired with this gothic because the two were drawn to
 * the same proportions, so the pairing was a family resemblance rather than a
 * contrast that had to be managed. It was also the one typographic decision
 * that kept the page from looking like every other landing page.
 *
 * It is gone by decision. With no face change available to mark a heading,
 * `.kitchen-display` in `globals.css` now carries the whole hierarchy on
 * weight and size — 300 against the body's 400, which is lighter than the
 * text it heads and is the part that has to be got right.
 *
 * ⚠️ `preload: false` STAYS, AND THE REASON IS UNCHANGED AND STILL
 * COUNTER-INTUITIVE. Measured on production: `/` shipped **363** font
 * preloads in **150 KB** of HTML against 5 in 14 KB for `/dine`. Google
 * serves these families as hundreds of numbered unicode-range slices — `[0]`,
 * `[1]`, … — not as the named subsets `subsets: ["latin"]` filters on, so the
 * filter matches nothing and next/font dutifully preloads every slice. 363
 * preloads do not make fonts arrive sooner; they saturate the connection and
 * push out the LCP resource, and LCP is a ranking input.
 *
 * Dropping the preload does not drop the font: `@font-face` still requests it
 * the moment it is used and `display: "swap"` governs what shows meanwhile.
 * That brief flash of the fallback is what the loading curtain covers (§246).
 *
 * Halving the families roughly halves that preload count, but the option is
 * kept rather than reverted — 180 preloads is not better than 363 for a
 * different reason, it is the same mistake at half scale.
 */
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
  /* ⚠️ ONE COLOUR, NOT A MEDIA-KEYED PAIR. The page is white for every
     reader now, so declaring a dark `themeColor` would paint the browser
     chrome near-black above a white page on exactly the devices the dark
     entry was meant to help. */
  themeColor: "#ffffff",
};

export default function KitchensLayout({ children }: LayoutProps<"/">) {
  return (
    <div
      /* ⚠️ `color-scheme: light` IS LOAD-BEARING, NOT TIDINESS. Without it a
         reader whose OS is dark gets browser-painted form controls — select
         menus, the autofill highlight, scrollbars inside `JoinForm` — in dark
         chrome on a white page. `.kitchen-page` is what `globals.css` hangs
         the forced `.nokvo-art` inversion on; both exist because this page
         opted out of the reader's theme. */
      style={{ colorScheme: "light" }}
      className={`${bodyGothic.variable} kitchen-page kitchen-sans relative flex min-h-dvh flex-col bg-kitchen-paper text-kitchen-ink`}
    >
      {/* ⚠️ THE REVEALS ARE HIDDEN BY THE STYLESHEET AND UN-HIDDEN BY AN
          OBSERVER, SO A READER WITH SCRIPTING OFF WOULD OTHERWISE GET A BLANK
          PAGE. `<noscript>` is the only mechanism that resolves this before
          first paint; a class set on mount cannot, because "on mount" is
          exactly what is not happening. */}
      <noscript>
        <style>{`[data-reveal]{opacity:1!important;transform:none!important;filter:none!important}`}</style>
      </noscript>
      {/* ⚠️ SERVER-RENDERED, AND FIRST IN THE TREE, which is what makes it a
          curtain rather than a flash. `BrandLoader` only lifts it — see that
          file for why the markup cannot live inside the island, and
          `globals.css` under "the door" for why the lifting also happens in
          CSS. Hidden from the accessibility tree whole: a screen reader is not
          waiting on a typeface, and announcing "loading" at it for 620ms is
          noise on a page that is already fully read out underneath. */}
      <div id="kitchen-loader" className="kitchen-loader" aria-hidden="true">
        <BrandSpinner />
      </div>
      <BrandLoader />
      <div className="relative z-1 flex w-full flex-1 flex-col overflow-x-clip">
        {children}
      </div>
    </div>
  );
}
