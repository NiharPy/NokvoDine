import LegalDocument from "@/components/LegalDocument";

/**
 * One published policy.
 *
 * The document is fetched at read time rather than built in, for the reason
 * `app/api/legal.py` gives: the markdown in `app/legal/` is the single source,
 * and a copy compiled into the frontend bundle would be a second one that could
 * ship a version behind the backend's.
 */
export default async function LegalDocumentPage({
  params,
}: PageProps<"/legal/[slug]">) {
  const { slug } = await params;
  return <LegalDocument slug={slug} />;
}
