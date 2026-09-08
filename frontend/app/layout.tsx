import type { Metadata } from "next";
import { Geist, Geist_Mono } from "next/font/google";
import "./globals.css";
import { GOOGLE_SITE_VERIFICATION, SITE_URL } from "@/lib/site";

const geistSans = Geist({
  variable: "--font-geist-sans",
  subsets: ["latin"],
});

const geistMono = Geist_Mono({
  variable: "--font-geist-mono",
  subsets: ["latin"],
});

export const metadata: Metadata = {
  /**
   * ⚠️ THE ONE THING IN THIS FILE THE PUBLIC PAGES CANNOT DECLARE THEMSELVES.
   * `metadataBase` is inherited, not composed: a nested route can override it
   * but cannot supply it for the tree, and without it Next resolves every
   * `openGraph.images` and `alternates.canonical` as a relative path — then
   * warns and DROPS the OG image, because a scraper fetching the tag has no
   * document to resolve it against. Setting it here is what makes the absolute
   * urls on `/` and `/dine` work at all.
   *
   * It affects nothing else. The console, the admin screens and the token
   * pages declare no OG tags and no canonicals, so there is nothing for a base
   * url to apply to.
   */
  metadataBase: SITE_URL,
  title: "NOKVO Dine",
  description: "Restaurant console for NOKVO Dine.",

  /**
   * Search Console's ownership check, and the second thing in this file that
   * has to live at the ROOT rather than on the public pages.
   *
   * ⚠️ IT IS INHERITED, WHICH IS THE ONLY REASON ONE DECLARATION IS ENOUGH.
   * Next merges metadata field by field down the segment chain, and neither
   * `app/dine/layout.tsx` nor `app/(kitchens)/layout.tsx` declares
   * `verification` — so both public pages carry the tag without repeating it.
   * A copy on each would be the drift `lib/site.ts:ORG` already warns about.
   *
   * ⚠️ AND IT MUST BE DEPLOYED BEFORE "Verify" IS PRESSED. Google fetches the
   * live page; a token that exists only in this repository proves nothing, and
   * a failed verification has to be retried from the Search Console side.
   *
   * Guarded rather than passed straight through: `??` in `lib/site.ts` catches
   * an UNSET variable, not one set to the empty string, and
   * `verification: { google: "" }` renders an empty tag that reads to a crawler
   * as a broken claim rather than no claim.
   */
  verification: GOOGLE_SITE_VERIFICATION
    ? { google: GOOGLE_SITE_VERIFICATION }
    : undefined,
};

export default function RootLayout({ children }: LayoutProps<"/">) {
  return (
    <html
      lang="en"
      className={`${geistSans.variable} ${geistMono.variable} h-full antialiased`}
    >
      <body className="min-h-full flex flex-col">{children}</body>
    </html>
  );
}
