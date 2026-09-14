import type { Metadata } from "next";

import MarketingConsole from "@/components/marketing/MarketingConsole";

/**
 * ⚠️ A SERVER COMPONENT WRAPPING A CLIENT ONE, SO THE PAGE KEEPS ITS TITLE.
 * `export const metadata` is not available in a Client Component, and this file
 * had one before the console was built — converting the whole page to
 * `"use client"` silently dropped it. `node_modules/next/dist/docs` states the
 * remedy directly: *"keep your page.tsx as a Server Component and move the
 * Client Component logic to a separate file"*.
 */
export const metadata: Metadata = { title: "Marketing · NOKVO Dine" };

export default function MarketingPage() {
  return <MarketingConsole />;
}
