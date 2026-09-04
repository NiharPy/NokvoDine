"use client";

import Link from "next/link";
import { useEffect, useState } from "react";

import Markdown from "@/components/Markdown";
import { legalDocument, type LegalDocumentBody } from "@/lib/api";

/**
 * Renders one policy from `/api/legal/{slug}`.
 *
 * ⚠️ A DOCUMENT THAT FAILS TO LOAD SAYS SO AND GIVES A WAY THROUGH. A blank
 * page where a privacy policy should be is worse than an error: somebody may be
 * standing at a checkout tick that says they have read it, or trying to find
 * out how to delete their data. The fallback names the contact address, which
 * is the thing they were looking for anyway.
 */
type Loaded = {
  /** Which slug this result belongs to. */
  slug: string;
  doc: LegalDocumentBody | null;
  failed: boolean;
};

export default function LegalDocument({ slug }: { slug: string }) {
  const [loaded, setLoaded] = useState<Loaded>({ slug, doc: null, failed: false });

  useEffect(() => {
    let live = true;
    legalDocument(slug)
      .then((doc) => live && setLoaded({ slug, doc, failed: false }))
      .catch(() => live && setLoaded({ slug, doc: null, failed: true }));
    return () => {
      live = false;
    };
  }, [slug]);

  // ⚠️ THE RESULT CARRIES THE SLUG IT IS FOR, RATHER THAN THE EFFECT CLEARING
  // STATE ON THE WAY IN. Resetting with `setDoc(null)` in the effect body is a
  // synchronous setState inside an effect — a cascading render, and a lint
  // error in this repo. Comparing instead means a result for the previous
  // document can never be shown under the new one's heading, which is the bug
  // the reset existed to prevent.
  const { doc, failed } = loaded.slug === slug ? loaded : { doc: null, failed: false };

  return (
    <main className="mx-auto w-full max-w-2xl px-5 py-12">
      <Link
        href="/legal"
        className="text-xs text-neutral-500 underline underline-offset-2"
      >
        ← All policies
      </Link>

      <div className="mt-6">
        {failed && (
          <div className="text-sm leading-relaxed">
            <p>This document could not be loaded. Please try again shortly.</p>
            <p className="mt-3 text-neutral-600 dark:text-neutral-400">
              If you need it now, or you are asking about your data, email{" "}
              <a
                href="mailto:support@nokvo.org"
                className="underline underline-offset-2"
              >
                support@nokvo.org
              </a>
              .
            </p>
          </div>
        )}
        {!doc && !failed && (
          <p className="text-sm text-neutral-500">Loading…</p>
        )}
        {doc && (
          <>
            <Markdown source={doc.markdown} />
            <p className="mt-12 border-t border-black/10 pt-4 text-xs text-neutral-500 dark:border-white/10">
              Version {doc.version}. Questions:{" "}
              <a
                href="mailto:support@nokvo.org"
                className="underline underline-offset-2"
              >
                support@nokvo.org
              </a>
            </p>
          </>
        )}
      </div>
    </main>
  );
}
