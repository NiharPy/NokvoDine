import type { Metadata, Viewport } from "next";
import { Instrument_Serif } from "next/font/google";

/**
 * The room a diner's own orders sit in.
 *
 * ⚠️ THE DINE IDENTITY, NOT THE CONSOLE'S, and that is a deliberate departure
 * from `/t/<token>`. That page is opened from a restaurant's WhatsApp mid-
 * delivery and belongs to that order; this one is opened from the NOKVO Dine
 * bot, and the diner has just been talking to it. Landing in a different
 * visual world would read as a different company's page — which, on a link
 * that opens somebody's whole order history, is exactly the moment to look
 * like who you said you were.
 *
 * `noindex`: this URL carries a credential. It should never be in a search
 * result, and a crawler that somehow reached one would find an expired link
 * anyway.
 */
const displaySerif = Instrument_Serif({
  weight: "400",
  subsets: ["latin"],
  display: "swap",
  variable: "--font-instrument-serif",
});

export const metadata: Metadata = {
  title: "Your orders · NOKVO Dine",
  description: "Your NOKVO Dine orders and invoices.",
  robots: { index: false, follow: false },
};

export const viewport: Viewport = {
  width: "device-width",
  initialScale: 1,
  viewportFit: "cover",
  themeColor: [
    { media: "(prefers-color-scheme: light)", color: "#faf3e9" },
    { media: "(prefers-color-scheme: dark)", color: "#1c1815" },
  ],
};

export default function HistoryLayout({
  children,
}: {
  children: React.ReactNode;
}) {
  return (
    <div
      className={`${displaySerif.variable} relative flex min-h-dvh flex-col bg-dine-bg text-dine-ink`}
    >
      {/* The ambient wash, but not the grain: a page whose main job is a
          printable document should not put noise behind the numbers. */}
      <div className="dine-aurora print:hidden" aria-hidden="true" />
      <div className="relative z-[1] flex w-full flex-1 flex-col">
        {children}
      </div>
    </div>
  );
}
