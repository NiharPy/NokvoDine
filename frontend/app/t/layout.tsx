import type { Metadata, Viewport } from "next";

import "./track.css";

/**
 * The room a live delivery is watched from.
 *
 * ⚠️ `noindex`, AND IT MATTERS MORE HERE THAN ON THE OTHER TOKEN PAGES. This
 * URL carries a credential that resolves to somebody's home address and, while
 * a trip is live, a named worker's position. It should never be in a search
 * result.
 *
 * ⚠️ NO NOKVO IDENTITY, WHICH IS THE DEPARTURE `app/h/layout.tsx` names. The
 * link arrives in a restaurant's own WhatsApp thread about that restaurant's
 * order; the page wears neutral surfaces and puts the kitchen's name at the
 * top. `track.css` argues it at length.
 */
export const metadata: Metadata = {
  title: "Your order",
  description: "Where your order is.",
  robots: { index: false, follow: false },
};

export const viewport: Viewport = {
  width: "device-width",
  initialScale: 1,
  viewportFit: "cover",
  // The page runs edge to edge in the WhatsApp in-app browser, so the status
  // bar behind it has to be told which ground it is sitting on.
  themeColor: [
    { media: "(prefers-color-scheme: light)", color: "#f7f7f9" },
    { media: "(prefers-color-scheme: dark)", color: "#232529" },
  ],
};

export default function TrackingLayout({
  children,
}: {
  children: React.ReactNode;
}) {
  return children;
}
