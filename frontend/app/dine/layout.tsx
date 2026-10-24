import type { Metadata, Viewport } from "next";
import { Instrument_Serif } from "next/font/google";
import { DineShell } from "@/components/dine/DineShell";
import JsonLd from "@/components/seo/JsonLd";
import {
  breadcrumbs,
  graph,
  organization,
  service,
  webPage,
  website,
} from "@/lib/seo/schema";
import "./dine.css";

const displaySerif = Instrument_Serif({
  weight: "400",
  subsets: ["latin"],
  display: "swap",
  variable: "--font-instrument-serif",
});

const TITLE = "Order food on WhatsApp in Hyderabad — NOKVO Dine";
const DESCRIPTION =
  "Find kitchens near you in Hyderabad and order on WhatsApp — no app to install. Delivery quoted before you pay, and a tracking link that knows where your rider is.";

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

export const viewport: Viewport = {
  width: "device-width",
  initialScale: 1,
  viewportFit: "cover",
  interactiveWidget: "resizes-content",
  themeColor: [
    { media: "(prefers-color-scheme: light)", color: "#f7f3eb" },
    { media: "(prefers-color-scheme: dark)", color: "#1d1a16" },
  ],
};

/**
 * ⚠️ THE GRAPH LIVES HERE, NOT IN `page.tsx`, AND MOVING IT IS THE WHOLE
 * REASON `/dine` HAS STRUCTURED DATA AT ALL (§249).
 *
 * `JsonLd` promises that "a crawler that does not execute JavaScript — which
 * includes several of the answer-engine fetchers named in `app/robots.ts` —
 * only ever sees what the server sent". On this route that promise was not
 * being kept: the graph was rendered by `page.tsx`, `page.tsx` is `children`,
 * and `DineShell` below gates `children` behind `location === null`. The
 * server render therefore contained `LocationGate` and nothing else — no
 * `Organization`, no `WebSite`, no `WebPage`, no `Service`, no breadcrumbs.
 * Verified against the built response: `<script type="application/ld+json">`
 * did not appear in the HTML of `/dine` at all, while `/` had it inline.
 *
 * Here it is a sibling of `DineShell` rather than its child, so it is in the
 * first response whatever the reader does about location.
 *
 * ⚠️ THE FAQ STILL CANNOT JOIN IT. The answers are inside the gated subtree,
 * so `faqPage()` here would describe text the initial response does not
 * contain — see the long note in `page.tsx`. Moving the graph out does not
 * move the FAQ out.
 */
export default function DineLayout({ children }: LayoutProps<"/dine">) {
  return (
    <div className={`${displaySerif.variable} dine-experience relative min-h-dvh`}>
      <JsonLd
        schema={graph([
          organization(),
          website(),
          webPage({ path: "/dine", name: TITLE, description: DESCRIPTION }),
          service({
            name: "Food ordering on WhatsApp",
            description:
              "Discover restaurants near you in Hyderabad and order from them on WhatsApp, with delivery quoted before payment and live order tracking.",
            audience: "Diners",
          }),
          breadcrumbs([
            { name: "NOKVO Dine", path: "/" },
            { name: "Order food", path: "/dine" },
          ]),
        ])}
      />
      <DineShell>{children}</DineShell>
    </div>
  );
}
