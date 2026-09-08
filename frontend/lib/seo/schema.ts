import { absolute, ORG, SITE_ORIGIN } from "@/lib/site";

/**
 * The JSON-LD graph, built rather than hand-written.
 *
 * ⚠️ EVERY BUILDER HERE TAKES ITS TEXT FROM THE PAGE THAT RENDERS IT. Google
 * treats structured data describing content a visitor cannot see as spam, and
 * it is one of the few things that draws a MANUAL ACTION rather than a silent
 * ranking loss. `faqPage` therefore has no copy of its own — it is handed the
 * same array the page maps over to draw the visible list, so the two are
 * incapable of drifting apart. Do not add a question here that is not on the
 * page.
 *
 * ⚠️ `@id`s ARE ABSOLUTE AND STABLE. They are how the separate nodes below
 * become one graph rather than four unrelated blobs — `WebPage.isPartOf`
 * points at the `WebSite` `@id`, and `publisher` points at the `Organization`
 * `@id`. A relative or per-render id breaks those joins.
 */

export type Faq = { q: string; a: string };

const ORG_ID = absolute("/#organization");
const SITE_ID = absolute("/#website");

/** The legal entity. Referenced by `@id` from every page's publisher. */
export function organization() {
  return {
    "@type": "Organization",
    "@id": ORG_ID,
    name: ORG.name,
    legalName: ORG.legalName,
    url: SITE_ORIGIN,
    email: ORG.email,
    logo: {
      "@type": "ImageObject",
      url: absolute("/brand/nokvo-dine-lockup.png"),
    },
    address: {
      "@type": "PostalAddress",
      addressLocality: ORG.city,
      addressRegion: ORG.region,
      addressCountry: ORG.country,
    },
    contactPoint: {
      "@type": "ContactPoint",
      contactType: "customer support",
      email: ORG.email,
      areaServed: ORG.country,
      availableLanguage: ["en", "hi", "te"],
    },
  };
}

/**
 * The site itself.
 *
 * ⚠️ NO `SearchAction`. The sitelinks search box needs a url template that
 * runs a SITE search and returns results; NOKVO has no such page — `/dine`'s
 * concierge is a chat behind a location gate, not a `?q=` endpoint. Claiming
 * one that 404s is worse than claiming nothing.
 */
export function website() {
  return {
    "@type": "WebSite",
    "@id": SITE_ID,
    name: ORG.name,
    url: SITE_ORIGIN,
    publisher: { "@id": ORG_ID },
    inLanguage: "en-IN",
  };
}

export function webPage({
  path,
  name,
  description,
}: {
  path: string;
  name: string;
  description: string;
}) {
  return {
    "@type": "WebPage",
    "@id": `${absolute(path)}#webpage`,
    url: absolute(path),
    name,
    description,
    isPartOf: { "@id": SITE_ID },
    about: { "@id": ORG_ID },
    publisher: { "@id": ORG_ID },
    inLanguage: "en-IN",
  };
}

/**
 * What the business actually does, for the two different readers.
 *
 * `areaServed` is a real geographic claim and is the single strongest signal
 * either page sends about WHERE this works. It is Hyderabad because that is
 * where the kitchens are; widening it to "India" before that is true would be
 * a lie a crawler can check.
 */
export function service({
  name,
  description,
  audience,
}: {
  name: string;
  description: string;
  audience: string;
}) {
  return {
    "@type": "Service",
    name,
    description,
    serviceType: name,
    provider: { "@id": ORG_ID },
    areaServed: {
      "@type": "City",
      name: ORG.city,
      containedInPlace: {
        "@type": "AdministrativeArea",
        name: ORG.region,
      },
    },
    audience: { "@type": "Audience", audienceType: audience },
    availableChannel: {
      "@type": "ServiceChannel",
      serviceType: "WhatsApp",
      availableLanguage: ["en", "hi", "te"],
    },
  };
}

/** Handed the SAME array the page renders. See the warning at the top. */
export function faqPage(faqs: readonly Faq[]) {
  return {
    "@type": "FAQPage",
    mainEntity: faqs.map(({ q, a }) => ({
      "@type": "Question",
      name: q,
      acceptedAnswer: { "@type": "Answer", text: a },
    })),
  };
}

export function breadcrumbs(trail: readonly { name: string; path: string }[]) {
  return {
    "@type": "BreadcrumbList",
    itemListElement: trail.map(({ name, path }, index) => ({
      "@type": "ListItem",
      position: index + 1,
      name,
      item: absolute(path),
    })),
  };
}

/** Wraps the nodes into one `@graph`, which is how they stay joined. */
export function graph(nodes: object[]) {
  return { "@context": "https://schema.org", "@graph": nodes };
}
