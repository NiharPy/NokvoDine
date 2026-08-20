import type { Metadata, Viewport } from "next";
import { Instrument_Serif } from "next/font/google";

/**
 * The room the conversation sits in.
 *
 * On a phone the panel is the screen. From `lg` up it becomes a framed object
 * — inset, rounded, lifted off a warm ambient wash — rather than a mobile
 * column stranded in the middle of a 1440px void, which is what the first
 * version looked like on a laptop.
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

export const metadata: Metadata = {
  title: "NOKVO Dine",
  description: "Find something worth eating.",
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
    /* `h-dvh`, not `min-h-dvh`, and that distinction is the whole layout.
       A min-height is a floor, so the panel's `flex-1` had nothing definite to
       resolve against: it grew to its own `max-h`, the root grew with it, and
       the PAGE scrolled instead of the thread — which put the composer below
       the fold the moment an answer ran long. A definite height gives every
       `flex-1` and `min-h-0` beneath it something real to divide up, and
       `overflow-hidden` keeps the mistake from creeping back quietly. */
    <div
      className={`${displaySerif.variable} relative flex h-dvh flex-col justify-center overflow-hidden bg-dine-bg text-dine-ink lg:p-7`}
    >
      <div className="dine-aurora" aria-hidden="true" />
      <div className="dine-grain" aria-hidden="true" />
      <div className="dine-panel mx-auto flex min-h-0 w-full flex-1 flex-col lg:max-h-[54rem] lg:max-w-3xl">
        {children}
      </div>
    </div>
  );
}
