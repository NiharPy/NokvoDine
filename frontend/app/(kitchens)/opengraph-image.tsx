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
          /* The page's tokens, resolved to hex because Satori has no custom
             properties and no oklch: #ffffff is --kitchen-paper, #181818 is
             --kitchen-ink, and the greys below are ink at 55% and 38% on
             white. Keep them in step with globals.css by hand — nothing here
             can read that file. */
          background: "#ffffff",
          color: "#181818",
          padding: "72px 80px",
          fontFamily: "sans-serif",
        }}
      >
        <div style={{ display: "flex", alignItems: "center", gap: 16 }}>
          <div style={{ width: 34, height: 2, background: "#181818" }} />
          <div
            style={{
              fontSize: 21,
              letterSpacing: 0,
              textTransform: "uppercase",
              color: "#a0a0a0",
            }}
          >
            NOKVO Dine — restaurant discovery + WhatsApp ordering
          </div>
        </div>

        {/* The hero's own order since §247: the promise is the display line
            and the name sits above it small, so the biggest text in a shared
            link says what Dine does rather than what it is called. */}
        <div style={{ display: "flex", flexDirection: "column" }}>
          <div style={{ fontSize: 76, lineHeight: 1.06, letterSpacing: -1.5 }}>
            Get discovered.
          </div>
          <div style={{ fontSize: 76, lineHeight: 1.06, letterSpacing: -1.5 }}>
            Take orders on WhatsApp.
          </div>
          <div
            style={{
              marginTop: 28,
              fontSize: 29,
              lineHeight: 1.4,
              color: "#8a8a8a",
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
            borderTop: "1px solid #e4e4e4",
            paddingTop: 26,
            fontSize: 23,
            color: "#a0a0a0",
          }}
        >
          <div style={{ display: "flex", color: "#181818", letterSpacing: 1 }}>
            NOKVO DINE
          </div>
          <div style={{ display: "flex" }}>dine.nokvo.org</div>
        </div>
      </div>
    ),
    size,
  );
}
