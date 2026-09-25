"use client";

import { usePathname } from "next/navigation";
import { useCallback, useEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";

import {
  ApiError,
  submitFeedback,
  type FeedbackKind,
} from "@/lib/api";

const OPTIONS: { kind: FeedbackKind; label: string }[] = [
  { kind: "feedback", label: "Feedback" },
  { kind: "feature", label: "Feature request" },
];

export default function FeedbackButton() {
  const pathname = usePathname();
  const [open, setOpen] = useState(false);
  const [kind, setKind] = useState<FeedbackKind>("feedback");
  const [message, setMessage] = useState("");
  const [busy, setBusy] = useState(false);
  const [sent, setSent] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const panelRef = useRef<HTMLDivElement>(null);
  const textareaRef = useRef<HTMLTextAreaElement>(null);
  //: The control that opened the dialog, so focus can go back where it came
  //: from. Closing a modal and dropping focus to the top of the document is
  //: how a keyboard user loses their place on the page.
  const openerRef = useRef<HTMLButtonElement>(null);

  async function send() {
    const trimmed = message.trim();
    if (trimmed.length < 8) {
      setError("Please write a little more detail.");
      return;
    }

    setBusy(true);
    setError(null);
    try {
      await submitFeedback({ kind, message: trimmed, page_path: pathname });
      setMessage("");
      setSent(true);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Could not send feedback.");
    } finally {
      setBusy(false);
    }
  }

  const close = useCallback(() => {
    setOpen(false);
    setError(null);
    setSent(false);
    openerRef.current?.focus();
  }, []);

  // The same three things `MenuItemDialog` does, and for the same reasons:
  // Escape closes, the page behind stops scrolling under the modal, and both
  // are undone on unmount. This dialog claimed `aria-modal` without any of
  // them, which tells a screen reader the rest of the page is inert while
  // leaving it reachable by keyboard.
  useEffect(() => {
    if (!open) return;
    function onKey(event: KeyboardEvent) {
      if (event.key === "Escape") close();
    }
    document.addEventListener("keydown", onKey);
    const previous = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    return () => {
      document.removeEventListener("keydown", onKey);
      document.body.style.overflow = previous;
    };
  }, [open, close]);

  // Focus starts where the typing does. Guarded on `sent` so the confirmation
  // is not interrupted by focus jumping to a textarea that is no longer shown.
  useEffect(() => {
    if (open && !sent) textareaRef.current?.focus();
  }, [open, sent]);

  return (
    <>
      <button
        ref={openerRef}
        type="button"
        onClick={() => setOpen(true)}
        className="rounded-lg border border-black/15 px-3 py-1.5 text-sm transition hover:bg-black/5 dark:border-white/15 dark:hover:bg-white/5"
      >
        Feedback
      </button>

      {open && createPortal(
        <div
          className="fixed inset-0 z-50 flex items-center justify-center overflow-y-auto bg-black/35 px-4 py-6"
          onMouseDown={(event) => {
            // Only a click that STARTS on the backdrop closes — a drag that
            // ends there after selecting text in the textarea should not throw
            // away what was typed. Same rule as `MenuItemDialog`.
            if (!panelRef.current?.contains(event.target as Node)) close();
          }}
        >
          <div
            ref={panelRef}
            role="dialog"
            aria-modal="true"
            aria-labelledby="feedback-title"
            className="max-h-[calc(100dvh-3rem)] w-full max-w-lg overflow-y-auto rounded-lg border border-black/10 bg-white p-5 shadow-2xl dark:border-white/10 dark:bg-neutral-950"
          >
            <div className="flex items-start justify-between gap-4">
              <div>
                <h2 id="feedback-title" className="text-lg font-semibold">
                  Send feedback
                </h2>
                <p className="mt-1 text-sm text-neutral-500">
                  It goes straight to Nokvo&rsquo;s UltraAdmin feedback tab.
                </p>
              </div>
              <button
                type="button"
                onClick={close}
                className="rounded-md px-2 py-1 text-sm text-neutral-500 hover:bg-black/5 dark:hover:bg-white/10"
                aria-label="Close feedback form"
              >
                Close
              </button>
            </div>

            {sent ? (
              <div className="mt-5 rounded-lg border border-emerald-500/30 bg-emerald-500/10 px-4 py-3 text-sm text-emerald-700 dark:text-emerald-300">
                Thanks. We received it.
              </div>
            ) : (
              <div className="mt-5 space-y-4">
                <div className="flex flex-wrap gap-2">
                  {OPTIONS.map((option) => (
                    <button
                      key={option.kind}
                      type="button"
                      onClick={() => setKind(option.kind)}
                      className={`rounded-full border px-3 py-1.5 text-xs font-medium transition ${
                        kind === option.kind
                          ? "border-neutral-900 bg-neutral-900 text-white dark:border-white dark:bg-white dark:text-neutral-900"
                          : "border-black/10 text-neutral-600 hover:bg-black/5 dark:border-white/10 dark:text-neutral-400 dark:hover:bg-white/10"
                      }`}
                    >
                      {option.label}
                    </button>
                  ))}
                </div>

                <label className="block">
                  <span className="text-sm font-medium">What should we know?</span>
                  <textarea
                    ref={textareaRef}
                    value={message}
                    onChange={(event) => setMessage(event.target.value)}
                    rows={6}
                    maxLength={4000}
                    disabled={busy}
                    className="mt-2 w-full resize-y rounded-lg border border-black/15 bg-transparent px-3 py-2 text-sm outline-none transition focus:border-neutral-900 dark:border-white/15 dark:focus:border-white"
                    placeholder="Tell us what happened, or what you want Nokvo to support."
                  />
                </label>

                {error && (
                  <p className="text-sm text-red-600 dark:text-red-400">{error}</p>
                )}

                <div className="flex flex-wrap items-center justify-end gap-2">
                  <button
                    type="button"
                    onClick={close}
                    disabled={busy}
                    className="rounded-lg border border-black/15 px-3 py-1.5 text-sm transition hover:bg-black/5 disabled:opacity-50 dark:border-white/15 dark:hover:bg-white/5"
                  >
                    Cancel
                  </button>
                  <button
                    type="button"
                    onClick={() => void send()}
                    disabled={busy}
                    className="rounded-lg bg-neutral-900 px-3 py-1.5 text-sm font-medium text-white transition hover:bg-neutral-700 disabled:opacity-50 dark:bg-white dark:text-neutral-900 dark:hover:bg-neutral-200"
                  >
                    {busy ? "Sending..." : "Send"}
                  </button>
                </div>
              </div>
            )}
          </div>
        </div>,
        document.body,
      )}
    </>
  );
}
