import type { MetadataRoute } from "next";

import { absolute, SITE_ORIGIN } from "@/lib/site";

/**
 * `/robots.txt`, which until now was a 404.
 *
 * ⚠️ THESE FOUR PREFIXES ARE CREDENTIALS, NOT PAGES. README §70: the URLs
 * under `/r/`, `/t/`, `/h/` and `/a/` ARE bearer tokens — holding the link is
 * the whole of the authentication, which is why those routes send
 * `Referrer-Policy: no-referrer`. Only `/h/` sets `robots: {index:false}`
 * (`app/h/layout.tsx`); the other three set nothing, so this file is currently
 * the only thing standing between a shared tracking link and a search index.
 *
 * ⚠️ AND THAT IS WHY EVERY GROUP BELOW REPEATS THE SAME DISALLOW LIST.
 * robots.txt is NOT additive: a crawler obeys the single most specific
 * user-agent group that matches it and ignores every other one, `*` included.
 * So a bare `User-agent: GPTBot / Allow: /` would not inherit these rules — it
 * would REVOKE them for that one bot and hand it the token URLs. Naming an
 * agent means restating everything you want it to keep obeying.
 */

/** Shared by every group, for the reason above. */
const DISALLOW = ["/r/", "/t/", "/h/", "/a/"];

/**
 * Answer engines and their training crawlers, allowed deliberately.
 *
 * Named rather than left to the wildcard so the policy is a decision somebody
 * made and can revisit, instead of a side effect of `*`. The split is worth
 * knowing if it is ever narrowed: `OAI-SearchBot`, `ChatGPT-User`,
 * `Claude-User` and `PerplexityBot` fetch to ANSWER a question and are what
 * earns a citation; `GPTBot`, `Google-Extended` and `CCBot` gather corpora.
 * Blocking the second set costs nothing in live citations.
 */
const ANSWER_ENGINES = [
  "GPTBot",
  "OAI-SearchBot",
  "ChatGPT-User",
  "ClaudeBot",
  "Claude-User",
  "Claude-SearchBot",
  "PerplexityBot",
  "Perplexity-User",
  "Google-Extended",
  "CCBot",
  "Applebot-Extended",
  "Bytespider",
  "meta-externalagent",
];

export default function robots(): MetadataRoute.Robots {
  return {
    rules: [
      { userAgent: "*", allow: "/", disallow: DISALLOW },
      ...ANSWER_ENGINES.map((userAgent) => ({
        userAgent,
        allow: "/",
        disallow: DISALLOW,
      })),
    ],
    sitemap: absolute("/sitemap.xml"),
    host: SITE_ORIGIN,
  };
}
