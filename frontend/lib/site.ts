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
