/**
 * Where this site lives, for everything that needs an ABSOLUTE url.
 *
 * ⚠️ RELATIVE URLS ARE NOT AN OPTION FOR ANY OF THE CALLERS. `metadataBase`,
 * `og:image`, `og:url`, `<link rel="canonical">`, `robots.txt`'s sitemap line
 * and every `@id` in the JSON-LD are all read by machines that have no page to
 * resolve a relative path against — a social scraper fetches the tag, not the
 * document it came from. Next warns and drops OG images outright when
 * `metadataBase` is unset, which is the state this file exists to end.
 *
 * Env-driven with a production default, the same shape `next.config.ts` uses
 * for `NEXT_PUBLIC_IMAGE_HOST`: a preview deployment can point canonicals at
 * itself, and nothing has to be rebuilt to move domains.
 *
 * NO TRAILING SLASH. `new URL("/dine", ...)` and the template literals below
 * both add their own, and `https://dine.nokvo.org//dine` is a different URL to
 * a crawler than the one in the sitemap — which is exactly the kind of
 * duplicate that canonical tags exist to prevent rather than to create.
 */
export const SITE_ORIGIN = (
  process.env.NEXT_PUBLIC_SITE_URL ?? "https://dine.nokvo.org"
).replace(/\/+$/, "");

export const SITE_URL = new URL(SITE_ORIGIN);

/** Absolute url for a site-root-relative path. */
export function absolute(path: string): string {
  return `${SITE_ORIGIN}${path.startsWith("/") ? path : `/${path}`}`;
}

/**
 * Google Search Console's proof that we own this property.
 *
 * ⚠️ THIS IS NOT A SECRET AND MUST NOT BE TREATED AS ONE. Its entire job is to
 * be served publicly in the `<head>` where Google can read it — a token hidden
 * in a secret store verifies nothing. It grants no access: it proves ownership
 * of a domain to one Google account and does nothing else, which is why it
 * lives beside `SITE_ORIGIN` rather than in Key Vault.
 *
 * Env-driven with a production default, the same shape `SITE_ORIGIN` uses
 * above, so a preview deployment can carry its own or none at all.
 *
 * ⚠️ ACCEPTS EITHER FORM SEARCH CONSOLE OFFERS. It hands out the same token
 * twice — bare, for the `<meta>` tag, and prefixed `google-site-verification=`
 * for the DNS TXT record — and which one lands on a clipboard is chance. The
 * prefixed form pasted into a meta tag verifies nothing and fails silently, so
 * it is stripped here rather than left as a trap for whoever rotates it.
 */
export const GOOGLE_SITE_VERIFICATION = (
  process.env.NEXT_PUBLIC_GOOGLE_SITE_VERIFICATION ??
  "google-site-verification=yFjtTc3WuR8EYmuHXyR-BJa-jOQ1ivk-EA757X0X4tY"
)
  .trim()
  .replace(/^google-site-verification=/, "");

/**
 * The legal entity behind the product, in one place because it is asserted in
 * three: the landing page footer, the `Organization` JSON-LD, and the
 * `publisher` of both pages. README §92-era lesson — a fact repeated in three
 * files drifts in two of them.
 */
export const ORG = {
  legalName: "NOKVO AI LLP",
  name: "NOKVO Dine",
  email: "support@nokvo.org",
  city: "Hyderabad",
  region: "Telangana",
  country: "IN",
} as const;
