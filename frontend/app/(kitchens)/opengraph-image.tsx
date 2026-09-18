import { ImageResponse } from "next/og";

/**
 * The link preview for `/`.
 *
 * ⚠️ A FILE CONVENTION, NOT A COMPONENT ANYONE IMPORTS. Next finds this by its
 * name, renders it at build time, and writes the `og:image` and
 * `twitter:image` tags — with absolute url, width, height and type — into the
 * head of this route. That is why `app/(kitchens)/layout.tsx` sets no
 * `openGraph.images`: doing so would replace these generated tags with worse
 * hand-written ones. It needs `metadataBase` on the root layout to resolve the
 * absolute url, which is the reason that line was added.
 *
 * ⚠️ NO IMPORTED ARTWORK AND NO WEBFONT, ON PURPOSE. `ImageResponse` renders
 * in a constrained Satori runtime with no browser: a remote asset would need a
 * network fetch at build, and a custom face would need the font file loaded
 * and passed in. Type and rules only means this cannot break the build the day
 * an asset moves.
 *
 * ⚠️ EVERY `div` WITH MORE THAN ONE CHILD DECLARES `display: flex`. Satori has
 * no block layout and throws rather than guessing.
 */

export const alt =
  "NOKVO Dine: restaurant discovery and WhatsApp ordering in Hyderabad";
export const size = { width: 1200, height: 630 };
export const contentType = "image/png";

export default function OpengraphImage() {
  return new ImageResponse(
    (
      <div
        style={{
          width: "100%",
          height: "100%",
          display: "flex",
          flexDirection: "column",
          justifyContent: "space-between",
          background: "#fbfbfc",
          color: "#141517",
          padding: "72px 80px",
          fontFamily: "sans-serif",
        }}
      >
        <div style={{ display: "flex", alignItems: "center", gap: 16 }}>
          <div style={{ width: 34, height: 2, background: "#141517" }} />
          <div
            style={{
              fontSize: 21,
              letterSpacing: 0,
              textTransform: "uppercase",
              color: "#6b6d72",
            }}
          >
            Restaurant discovery + WhatsApp ordering
          </div>
        </div>

        <div style={{ display: "flex", flexDirection: "column" }}>
          <div style={{ fontSize: 82, lineHeight: 1.05, letterSpacing: 0 }}>
            NOKVO Dine
          </div>
          <div style={{ fontSize: 48, lineHeight: 1.2, letterSpacing: 0, marginTop: 18 }}>
            Get discovered. Take orders on WhatsApp.
          </div>
          <div
            style={{
              marginTop: 28,
              fontSize: 29,
              lineHeight: 1.4,
              color: "#55575c",
              maxWidth: 880,
            }}
          >
            Reach nearby diners and build your direct business.
            No Dine commission on food orders.
          </div>
        </div>

        <div
          style={{
            display: "flex",
            alignItems: "center",
            justifyContent: "space-between",
            borderTop: "1px solid #dcdde0",
            paddingTop: 26,
            fontSize: 23,
            color: "#6b6d72",
          }}
        >
          <div style={{ display: "flex", color: "#141517", letterSpacing: 1 }}>
            NOKVO DINE
          </div>
          <div style={{ display: "flex" }}>dine.nokvo.org</div>
        </div>
      </div>
    ),
    size,
  );
}
