import type { NextConfig } from "next";

// Menu photos are served from Azure Blob, so next/image needs the host
// allow-listed. Kept in an env var because the storage account differs per
// environment — hardcoding it would break the moment this leaves the test tier.
const imageHost = process.env.NEXT_PUBLIC_IMAGE_HOST;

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
    remotePatterns: imageHost
      ? [{ protocol: "https", hostname: imageHost, pathname: "/**" }]
      : [],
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
