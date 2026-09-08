import type { MetadataRoute } from "next";

import { absolute } from "@/lib/site";

/**
 * `/sitemap.xml`, which until now was a 404.
 *
 * ⚠️ TWO URLS, AND THAT IS THE WHOLE FILE ON PURPOSE. These are the only two
 * public, indexable surfaces the product has: `/` recruits kitchens and
 * `/dine` sells dinner. Everything else is either a console behind auth, a
 * token URL that must never be indexed (see `robots.ts`), or legal boilerplate
 * that would only dilute what the two pages are competing on.
 *
 * ⚠️ A SITEMAP IS A CLAIM, NOT A WISH LIST. Listing a URL that is thin,
 * redirected or noindexed spends crawl budget and tells Search Console the
 * site does not know its own shape. `/home` is deliberately absent: it is a
 * client-side redirect stub, not a destination.
 *
 * `changeFrequency` and `priority` are advisory and largely ignored by Google
 * — they are here because Bing and several answer-engine crawlers still read
 * them, and they cost one line each.
 */
export default function sitemap(): MetadataRoute.Sitemap {
  const now = new Date();
  return [
    {
      url: absolute("/"),
      lastModified: now,
      changeFrequency: "weekly",
      priority: 1,
    },
    {
      url: absolute("/dine"),
      lastModified: now,
      changeFrequency: "daily",
      priority: 0.9,
    },
  ];
}
