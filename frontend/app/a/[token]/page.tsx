"use client";

import { use, useEffect, useState } from "react";

import Markdown from "@/components/Markdown";
import {
  ApiError,
  acceptTerms,
  agreement,
  type Agreement,
} from "@/lib/api";

/**
 * The restaurant owner's acceptance page, opened from a link on their own phone.
 *
 * ⚠️ THIS PAGE EXISTS SO THAT THE OWNER IS THE ONE WHO ACCEPTS. Onboarding
 * happens on a NOKVO rep's laptop with the owner standing beside them, and the
 * easy build is a checkbox the rep ticks. That produces a record saying NOKVO's
 * own employee asserted the counterparty agreed — which is worth nothing in the
 * one situation the record exists for. The link moves the act onto the owner's
 * device, and what the server stores is the address, browser, time and typed
 * name that make it evidence rather than an assertion.
 *
 * ⚠️ IT IS A PHONE PAGE FIRST. The person reading it is standing in their own
 * restaurant holding a phone, mid-conversation, possibly on a slow connection.
 * So: one column, real body text, the accept control pinned where a thumb
 * reaches it, and no step that needs a second device.
 */
export default function AcceptancePage({
  params,
}: {
  params: Promise<{ token: string }>;
}) {
  const { token } = use(params);

  const [doc, setDoc] = useState<Agreement | null>(null);
  const [name, setName] = useState("");
  const [agreed, setAgreed] = useState(false);
  const [done, setDone] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let live = true;
    agreement(token)
      .then((a) => {
        if (!live) return;
        setDoc(a);
        setDone(a.already_accepted);
      })
      .catch((err) => {
        if (!live) return;
        setError(
          err instanceof ApiError
            ? err.message
            : "This link could not be opened.",
        );
      });
    return () => {
      live = false;
    };
  }, [token]);

  async function submit(event: React.FormEvent) {
    event.preventDefault();
    setBusy(true);
    setError(null);
    try {
      await acceptTerms(token, name.trim());
      setDone(true);
    } catch (err) {
      setError(
        err instanceof ApiError ? err.message : "That did not go through.",
      );
    } finally {
      setBusy(false);
    }
  }

  if (error && !doc) {
    return (
      <main className="mx-auto w-full max-w-lg px-5 py-16 text-center">
        <h1 className="text-lg font-semibold">This link doesn&rsquo;t work</h1>
        <p className="mt-2 text-sm text-neutral-600 dark:text-neutral-400">
          {error}
        </p>
      </main>
    );
  }

  if (!doc) {
    return (
      <main className="mx-auto w-full max-w-lg px-5 py-16">
        <p className="text-sm text-neutral-500">Loading the agreement…</p>
      </main>
    );
  }

  if (done) {
    return (
      <main className="mx-auto w-full max-w-lg px-5 py-16 text-center">
        <div className="mx-auto flex h-12 w-12 items-center justify-center rounded-full bg-green-100 text-2xl dark:bg-green-900/40">
          ✓
        </div>
        <h1 className="mt-4 text-lg font-semibold">
          Accepted for {doc.restaurant_name}
        </h1>
        <p className="mt-2 text-sm text-neutral-600 dark:text-neutral-400">
          You can close this page. Your NOKVO rep can carry on.
        </p>
        <a
          href="/terms"
          className="mt-6 inline-block text-sm underline underline-offset-2"
        >
          Read the agreement again
        </a>
      </main>
    );
  }

  return (
    <main className="mx-auto w-full max-w-2xl px-5 py-10 pb-40">
      <header className="mb-6">
        <p className="text-xs font-medium uppercase tracking-wide text-neutral-500">
          Agreement for
        </p>
        <h1 className="mt-1 text-xl font-semibold">{doc.restaurant_name}</h1>
        <p className="mt-2 text-sm text-neutral-600 dark:text-neutral-400">
          Please read this before accepting. It sets out what NOKVO does, what
          stays your responsibility, and what you pay.
        </p>
      </header>

      <div className="rounded-xl border border-black/10 p-5 dark:border-white/10">
        <Markdown source={doc.markdown} />
      </div>

      {/* Pinned, because the document is long and the control should never be
          something you have to scroll back to find. */}
      <form
        onSubmit={submit}
        className="fixed inset-x-0 bottom-0 border-t border-black/10 bg-white/95 px-5 py-4 backdrop-blur dark:border-white/10 dark:bg-neutral-950/95"
      >
        <div className="mx-auto w-full max-w-2xl">
          <label className="flex items-start gap-2.5 text-sm">
            <input
              type="checkbox"
              checked={agreed}
              onChange={(e) => setAgreed(e.target.checked)}
              className="mt-0.5"
            />
            <span>
              I have read and accept these terms on behalf of{" "}
              <strong>{doc.restaurant_name}</strong>, and I am authorised to do
              so.
            </span>
          </label>

          <div className="mt-3 flex gap-2">
            <input
              type="text"
              value={name}
              onChange={(e) => setName(e.target.value)}
              placeholder="Your full name"
              autoComplete="name"
              disabled={busy}
              className="min-w-0 flex-1 rounded-lg border border-black/15 bg-transparent px-3 py-2 text-sm outline-none focus:border-neutral-500 dark:border-white/15"
            />
            <button
              type="submit"
              disabled={busy || !agreed || name.trim().length < 2}
              className="shrink-0 rounded-lg bg-neutral-900 px-5 py-2 text-sm font-medium text-white disabled:opacity-50 dark:bg-white dark:text-neutral-900"
            >
              {busy ? "…" : "Accept"}
            </button>
          </div>

          {error && (
            <p className="mt-2 text-sm text-red-600 dark:text-red-400">
              {error}
            </p>
          )}
        </div>
      </form>
    </main>
  );
}
