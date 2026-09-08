import type { Metadata, Viewport } from "next";
import { Instrument_Serif } from "next/font/google";

/**
 * The room the marketplace sits in.
 *
 * ⚠️ A REAL SEGMENT, `app/dine/`, NOT THE ROUTE GROUP IT WAS. README §85: the
 * marketplace is back at `/dine` and `/` is the page that recruits kitchens,
 * so the parentheses trick — which existed only to let this layout wrap `/`
 * and nothing else — is not needed. A nested layout on a real segment already
 * wraps that segment alone.
 *
 * It still cannot be the root layout: `app/layout.tsx` wraps every route in
 * the product, and moving the aurora, the grain and the display serif up there
 * would paint them across the console, the admin screens and the rider page as
 * well.
 *
 * ⚠️ THE REDIRECT IS GONE, AND THAT IS THE POINT OF THE MOVE. Every `/dine`
 * link the backend has ever emitted — `app/platform_bot/links.py` over
 * WhatsApp, `app/orders/notify.py` in a cancellation, and
 * `app/catalog/product.py`'s `…/dine?r=&i=` on every product in the Meta
 * catalog — now lands on this page directly instead of taking a hop through
 * `/`. Those generators were deliberately never rewritten (§80), which is
 * exactly why moving back costs nothing.
 *
 * ⚠️ THIS USED TO BE A FIXED-HEIGHT FRAME, AND THE CHANGE IS LOAD-BEARING. It
 * held the page to `h-dvh` with `overflow-hidden` so that the chat's `flex-1`
 * thread had something definite to resolve against and the composer never fell
 * below the fold. A marketplace has to scroll, so a page that cannot is no
 * longer an option.
 *
 * The constraint was not wrong, it was in the wrong place: it now lives inside
 * `ChatDock`, which is the thing that actually needed a definite height. The
 * page scrolls; the sheet does not.
 *
 * The frame is gone with it. A marketplace inset in a rounded card at
 * `max-w-3xl` would be a shop window rather than a shop — the rails want the
 * width, and the warm wash and grain still carry the room.
 */

/**
 * The display face, loaded only on this route.
 *
 * The console is Geist throughout and stays that way; a tool an operator
 * stares at all shift should not be set in a display serif. This surface is a
 * consumer one, and the serif is doing the work the whole brief asks for —
 * one editorial face against a neutral UI face is most of the difference
 * between "a chat window" and "a product".
 *
 * `next/font` self-hosts it, so no request ever leaves for Google, and the
 * fallback stack in `--font-dine-display` is a real serif rather than the
 * browser default, so a failed fetch degrades to Iowan or Georgia instead of
 * to Times.
 */
const displaySerif = Instrument_Serif({
  weight: "400",
  subsets: ["latin"],
  display: "swap",
  variable: "--font-instrument-serif",
});

const TITLE = "Order food on WhatsApp in Hyderabad — NOKVO Dine";
const DESCRIPTION =
  "Find kitchens near you in Hyderabad and order on WhatsApp — no app to install. Delivery quoted before you pay, and a tracking link that knows where your rider is.";

/**
 * ⚠️ THE CANONICAL MATTERS MORE ON THIS ROUTE THAN ANYWHERE ELSE IN THE
 * PRODUCT. Every `/dine` link the backend emits carries query parameters —
 * `app/catalog/product.py` puts `…/dine?r=<slug>&i=<slug>` on every product in
 * the Meta catalog, and `app/platform_bot/links.py` sends its own over
 * WhatsApp. To a crawler each of those is a separate URL with the same
 * content, which is a duplicate-content set the size of the catalogue. One
 * self-referencing canonical collapses the lot back onto `/dine`.
 *
 * `openGraph.images` is deliberately absent — `opengraph-image.tsx` in this
 * folder is a file convention and Next generates better tags from it than a
 * hand-written url would be.
 */
export const metadata: Metadata = {
  title: TITLE,
  description: DESCRIPTION,
  alternates: { canonical: "/dine" },
  keywords: [
    "order food on WhatsApp",
    "food delivery Hyderabad",
    "restaurants near me Hyderabad",
    "WhatsApp food ordering",
    "order food without an app",
  ],
  openGraph: {
    type: "website",
    url: "/dine",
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

/**
 * `viewportFit: "cover"` is what makes `env(safe-area-inset-bottom)` return a
 * real value on a notched phone. Without it the composer sits under the home
 * indicator and the last thing a diner taps is the thing they cannot reach.
 *
 * `interactiveWidget: "resizes-content"` makes the on-screen keyboard shrink
 * the viewport instead of sliding over it, so `100dvh` stays honest and the
 * composer rides above the keyboard rather than behind it.
 *
 * Zoom is NOT disabled. Blocking pinch-zoom is an accessibility failure, and
 * the usual reason people reach for it — iOS auto-zooming when an input is
 * focused — is solved properly by giving the field a 16px font instead.
 */
export const viewport: Viewport = {
  width: "device-width",
  initialScale: 1,
  viewportFit: "cover",
  interactiveWidget: "resizes-content",
  themeColor: [
    { media: "(prefers-color-scheme: light)", color: "#faf3e9" },
    { media: "(prefers-color-scheme: dark)", color: "#1c1815" },
  ],
};

export default function DineLayout({ children }: LayoutProps<"/dine">) {
  return (
    /* `min-h-dvh` now, not `h-dvh`: a floor rather than a ceiling, because the
       content is what decides the height. The aurora and grain are already
       `position: fixed`, so they stay put while the rails scroll past them
       rather than scrolling away with the first screen. */
    <div
      className={`${displaySerif.variable} relative flex min-h-dvh flex-col bg-dine-bg text-dine-ink`}
    >
      <div className="dine-aurora" aria-hidden="true" />
      <div className="dine-grain" aria-hidden="true" />
      {/* Full width, not a centred column: the sticky header inside has its own
          background, and a header that stops short of the viewport edges reads
          as a floating bar rather than as the top of the page. The rails do
          their own centring.

          `overflow-x-clip`, and it is not decoration: the rails are horizontal
          scrollers and a card that escapes its own row must not be able to make
          the PAGE scroll sideways. */}
      <div className="relative z-[1] flex w-full flex-1 flex-col overflow-x-clip">
        {children}
      </div>
    </div>
  );
}
