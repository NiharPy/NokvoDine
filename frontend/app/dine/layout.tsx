import type { Metadata, Viewport } from "next";
import { Instrument_Serif } from "next/font/google";
import { DineShell } from "@/components/dine/DineShell";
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

export default function DineLayout({ children }: LayoutProps<"/dine">) {
  return (
    <div className={`${displaySerif.variable} dine-experience relative min-h-dvh`}>
      <DineShell>{children}</DineShell>
    </div>
  );
}
