import Link from "next/link";

/**
 * The index of published policies.
 *
 * ⚠️ THIS IS WHERE `POLICY_URL` POINTS, and that is why it is an index rather
 * than a redirect to one document. The tick at checkout reads "I accept the
 * Terms **and** Privacy Policy" — two documents — so the one link beside it has
 * to reach both. Landing on either one alone would make the other unfindable at
 * the moment consent is given.
 *
 * Static: these are five files in the repository, and nothing here is
 * per-request. The list is written out rather than fetched so the page renders
 * without the backend — a policy page that needs an API to tell you which
 * policies exist is a policy page that goes down with the API.
 */

export const metadata = {
  title: "Policies · NOKVO Dine",
};

const SETS = [
  {
    heading: "If you order food",
    note: "For diners using NOKVO Dine on WhatsApp or the marketplace.",
    documents: [
      { slug: "customer-terms", title: "Customer Terms of Service" },
      { slug: "customer-privacy", title: "Privacy Policy" },
      { slug: "customer-deletion", title: "Data Deletion Policy" },
    ],
  },
  {
    heading: "If you run a restaurant",
    note: "For restaurants listed on NOKVO Dine.",
    documents: [
      // The agreement is served by `app/api/terms.py` and lives at `/terms`,
      // because it is signed rather than published. Linked here anyway: a
      // restaurant looking for "the terms" should not have to know that.
      { slug: null, href: "/terms", title: "Restaurant Terms of Service" },
      { slug: "restaurant-privacy", title: "Privacy Policy" },
      { slug: "restaurant-deletion", title: "Data Deletion Policy" },
    ],
  },
];

export default function LegalIndexPage() {
  return (
    <main className="mx-auto w-full max-w-2xl px-5 py-12">
      <h1 className="text-2xl font-semibold tracking-tight">Policies</h1>
      <p className="mt-3 text-sm leading-relaxed text-neutral-600 dark:text-neutral-400">
        NOKVO Dine is operated by NOKVO AI LLP, Hyderabad. These are the
        documents that govern using it — one set for diners, one for
        restaurants.
      </p>

      {SETS.map((set) => (
        <section key={set.heading} className="mt-10">
          <h2 className="text-base font-semibold">{set.heading}</h2>
          <p className="mt-1 text-sm text-neutral-600 dark:text-neutral-400">
            {set.note}
          </p>
          <ul className="mt-4 divide-y divide-black/10 border-y border-black/10 dark:divide-white/10 dark:border-white/10">
            {set.documents.map((doc) => (
              <li key={doc.title}>
                <Link
                  href={doc.href ?? `/legal/${doc.slug}`}
                  className="flex items-center justify-between gap-4 py-3.5 text-sm transition-colors hover:text-neutral-500"
                >
                  {doc.title}
                  <span aria-hidden="true">→</span>
                </Link>
              </li>
            ))}
          </ul>
        </section>
      ))}

      <p className="mt-12 text-xs leading-relaxed text-neutral-500">
        Questions about any of these, or about your data:{" "}
        <a
          href="mailto:support@nokvo.org"
          className="underline underline-offset-2"
        >
          support@nokvo.org
        </a>
        . To erase what NOKVO Dine remembers about what you like, reply{" "}
        <code className="rounded bg-black/5 px-1 py-0.5 font-mono dark:bg-white/10">
          FORGET ME
        </code>{" "}
        on WhatsApp.
      </p>
    </main>
  );
}
