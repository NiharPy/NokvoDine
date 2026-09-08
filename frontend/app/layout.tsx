import type { Metadata } from "next";
import { Geist, Geist_Mono } from "next/font/google";
import "./globals.css";
import { SITE_URL } from "@/lib/site";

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
