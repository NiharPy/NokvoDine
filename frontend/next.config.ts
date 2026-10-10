import type { NextConfig } from "next";

/**
 * Hosts `next/image` may load from. COMMA-SEPARATED, and the plural matters.
 *
 * ⚠️ **THIS WAS ONE HOST AND THAT IS WHY RESTAURANT COVERS DID NOT RENDER
 * (§222).** The comment here said "menu photos are served from Azure Blob", and
 * it was true of the photos that existed when it was written. `core/storage.py`
 * has since moved new uploads to Spaces — its own docstring says older
 * `menu_items.image_url` values "keep resolving while new uploads land in
 * Spaces" — so the product serves images from TWO hosts and the allow-list
 * named one.
 *
 * ⚠️ **AND THE FAILURE IS SILENT BY DESIGN, WHICH IS WHAT COST THE TIME.**
 * `next/image` refuses a host it was not given, and `dine/market/Cover.tsx`
 * catches `onError` and falls through to its typographic tier — correct
 * behaviour for a photo that will not load, and indistinguishable from a
 * restaurant that never uploaded one. An owner uploads a header image, the page
 * shows a letterpress "B", and nothing anywhere says why.
 *
 * ⚠️ **BAKED IN AT BUILD TIME.** Setting it in the environment alone does
 * nothing — `frontend/Dockerfile` takes it as an ARG. Changing it needs a
 * rebuild, which is also why `app/storage_check.py` now prints the host the
 * backend will actually emit: comparing the two is the only way to catch this
 * without a handset.
 */
const imageHosts = (process.env.NEXT_PUBLIC_IMAGE_HOST ?? "")
  .split(",")
  .map((host) => host.trim())
  .filter(Boolean);

// Where the FastAPI backend listens, for the dev-only proxy below.
const apiOrigin = process.env.DEV_API_ORIGIN;

// Hosts allowed to load dev-server resources cross-origin, comma-separated.
const devOrigins = (process.env.DEV_ALLOWED_ORIGINS ?? "")
  .split(",")
  .map((host) => host.trim())
  .filter(Boolean);

const nextConfig: NextConfig = {
  /**
   * ⚠️ REQUIRED BY `frontend/Dockerfile`, not a size optimisation. The runtime
   * stage copies `.next/standalone` and runs `node server.js`; without this
   * Next never emits that directory and the image builds fine and then fails to
   * start. Harmless in development, where `next dev` ignores it.
   */
  output: "standalone",

  images: {
    // ⚠️ `pathname` STAYS NARROW RATHER THAN BECOMING A WILDCARD HOST. Next
    // supports `**.digitaloceanspaces.com`, which would have fixed this
    // without an infra change and would also let anyone's bucket be optimised
    // through this deployment — the abuse the docs warn about under wildcard
    // patterns. Listing the hosts actually in use costs one env value.
    remotePatterns: imageHosts.map((hostname) => ({
      protocol: "https" as const,
      hostname,
      pathname: "/**",
    })),
  },

  /**
   * README §85. The marketplace is back at `/dine` and `/` is the page that
   * recruits restaurants, so the `/dine → /` hop added in §80 is GONE rather
   * than reversed — there is nothing left to redirect.
   *
   * ⚠️ THIS IS WHY §80's 307 WAS THE RIGHT CALL. Every `/dine` link the
   * backend has ever emitted — `app/platform_bot/links.py` over WhatsApp,
   * `app/orders/notify.py` in a cancellation, `app/catalog/product.py`'s
   * `…/dine?r=<slug>&i=<slug>` on every product in the Meta catalog — now
   * resolves directly again, and the generators never had to change in either
   * direction. Had §80 shipped the 308 that SEO would have preferred, every
   * browser that hit `/dine` once would still be caching the hop to `/`
   * today, and this move would have been unshippable without a cache-busting
   * path.
   *
   * `/partners` served this page for a day before it moved to `/`. The hop is
   * cheap insurance for a bookmark or a link in a message, and is 307 for the
   * same reason: it stays reversible.
   */
  async redirects() {
    return [{ source: "/partners", destination: "/", permanent: false }];
  },

  /**
   * DEV ONLY, AND OPT-IN: proxy `/api/*` to the backend so both live on one origin.
   *
   * WHY THIS EXISTS. Embedded Signup returns its code only to a page whose
   * domain is in the Meta app's Allowed Domains and Valid OAuth Redirect URIs,
   * HTTPS only — so testing it needs the console behind a tunnel. The console
   * and the backend are two ports, which would mean two tunnels and two
   * domains to allow-list, and ngrok's free tier gives one agent. Folding the
   * API onto the console's origin makes it one domain for both the popup and
   * the webhook callback.
   *
   * It also removes CORS and third-party-cookie questions from the test
   * entirely: same-origin requests carry the session cookie without
   * `allow_credentials` or SameSite=None being involved, so what breaks during
   * a signup test is the signup rather than the plumbing.
   *
   * OFF UNLESS `DEV_API_ORIGIN` IS SET, so the normal `npm run dev` keeps
   * talking to `NEXT_PUBLIC_API_URL` exactly as before. `rewrites` is a dev
   * server feature — production serves the two behind a real proxy, and this
   * must never be mistaken for that.
   */
  async rewrites() {
    if (!apiOrigin) return [];
    return [{ source: "/api/:path*", destination: `${apiOrigin}/api/:path*` }];
  },

  /**
   * Hosts permitted to load `/_next/*` cross-origin in development.
   *
   * NOT OPTIONAL WHEN TESTING THROUGH A TUNNEL, and it fails in a way that
   * looks like anything but this. Next blocks cross-origin dev resources by
   * default, so a page served through ngrok gets its HTML and some chunks,
   * silently loses others, and never finishes hydrating. Nothing appears in
   * the browser console: no error, no failed request that looks like ours —
   * just a React tree that renders and then runs no effects at all.
   *
   * The symptom that cost the time was a "Continue with Facebook" button stuck
   * on "Loading Facebook…", because `useFacebookSdk` never ran to append the
   * SDK. The refusal is only ever printed by the DEV SERVER, so when a page
   * behaves as though its effects are missing, read that log before anything
   * else. Empty in normal local development, where it is not needed.
   */
  ...(devOrigins.length ? { allowedDevOrigins: devOrigins } : {}),
};

export default nextConfig;
