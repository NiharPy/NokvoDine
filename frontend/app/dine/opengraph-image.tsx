import { ImageResponse } from "next/og";

/**
 * The link preview for `/dine`.
 *
 * ⚠️ THIS IS THE ONE THAT GETS SHARED. `/dine` is the url the bot sends over
 * WhatsApp (`app/platform_bot/links.py`), the one on every product in the Meta
 * catalog (`app/catalog/product.py`), and the one in a cancellation notice —
 * so it is pasted into chats constantly, and until now every one of those
 * pastes rendered as a bare grey rectangle with a domain under it.
 *
 * Warm rather than the landing page's paper, because it is the marketplace's
 * palette — see `--dine-bg` in `globals.css`. See the sibling file under
 * `app/(kitchens)/` for why there is no artwork and no webfont here.
 */

export const alt =
  "NOKVO Dine — order food on WhatsApp from kitchens near you in Hyderabad";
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
          background: "#faf3e9",
          color: "#1c1815",
          padding: "72px 80px",
          fontFamily: "sans-serif",
        }}
      >
        <div style={{ display: "flex", alignItems: "center", gap: 16 }}>
          <div style={{ width: 34, height: 2, background: "#1c1815" }} />
          <div
            style={{
              fontSize: 21,
              letterSpacing: 5,
              textTransform: "uppercase",
              color: "#7a6f63",
            }}
          >
            Hyderabad
          </div>
        </div>

        <div style={{ display: "flex", flexDirection: "column" }}>
          <div style={{ fontSize: 86, lineHeight: 1.05, letterSpacing: -1.5 }}>
            Find something
          </div>
          <div style={{ fontSize: 86, lineHeight: 1.05, letterSpacing: -1.5 }}>
            worth eating.
          </div>
          <div
            style={{
              marginTop: 28,
              fontSize: 29,
              lineHeight: 1.4,
              color: "#5c5248",
              maxWidth: 900,
            }}
          >
            Kitchens near you, ordered on WhatsApp. No app to install.
          </div>
        </div>

        <div
          style={{
            display: "flex",
            alignItems: "center",
            justifyContent: "space-between",
            borderTop: "1px solid #e2d6c6",
            paddingTop: 26,
            fontSize: 23,
            color: "#7a6f63",
          }}
        >
          <div style={{ display: "flex", color: "#1c1815", letterSpacing: 1 }}>
            NOKVO DINE
          </div>
          <div style={{ display: "flex" }}>dine.nokvo.org/dine</div>
        </div>
      </div>
    ),
    size,
  );
}
