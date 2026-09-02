"use client";

import { useEffect, useState } from "react";

import Markdown from "@/components/Markdown";
import { terms, type Terms } from "@/lib/api";

export default function TermsDocument() {
  const [doc, setDoc] = useState<Terms | null>(null);
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    let live = true;
    terms()
      .then((t) => live && setDoc(t))
      .catch(() => live && setFailed(true));
    return () => {
      live = false;
    };
  }, []);

  return (
    <main className="mx-auto w-full max-w-2xl px-5 py-12">
      {failed && (
        <p className="text-sm text-neutral-500">
          The agreement could not be loaded. Try again shortly.
        </p>
      )}
      {!doc && !failed && (
        <p className="text-sm text-neutral-500">Loading…</p>
      )}
      {doc && <Markdown source={doc.markdown} />}
    </main>
  );
}
