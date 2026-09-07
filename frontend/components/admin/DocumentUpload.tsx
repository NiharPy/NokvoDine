"use client";

import { useState } from "react";

import {
  ApiError,
  stageDocument,
  type BusinessType,
  type DocumentKind,
  type StagedDocument,
} from "@/lib/api";

/**
 * Collecting KYC documents while the owner is still in the room.
 *
 * ⚠️ THIS STEP HAPPENS BEFORE THE RESTAURANT EXISTS, WHICH IS THE POINT. The
 * requirement is that no restaurant is created without an incorporation
 * certificate and a business PAN — so the files are uploaded first and the
 * create call redeems the handles. Collecting them afterwards would mean a
 * restaurant on the platform owing documents, chased by email, indefinitely.
 *
 * ⚠️ GSTIN IS OPTIONAL AND SAYS SO. A restaurant below the registration
 * threshold genuinely has none, and §65 already handles that case by issuing
 * receipts rather than tax invoices. Marking it required would make reps invent
 * something.
 */

const KINDS: {
  kind: DocumentKind;
  label: string;
  hint: string;
}[] = [
  {
    kind: "incorporation",
    label: "Certificate of incorporation",
    hint: "The registration certificate for the business entity.",
  },
  {
    kind: "business_pan",
    label: "Business PAN",
    hint: "For a company or LLP, upload the entity PAN. For a sole proprietor, the proprietor's PAN is the business PAN.",
  },
  {
    kind: "gstin",
    label: "GSTIN certificate",
    hint: "Only if they are registered. Skip it if they are not.",
  },
];

function rowsFor(businessType: BusinessType) {
  if (businessType !== "sole_proprietor") {
    return KINDS.map((kind) => ({
      ...kind,
      required: kind.kind === "incorporation" || kind.kind === "business_pan",
    }));
  }

  return [
    {
      kind: "business_pan" as const,
      label: "Proprietor PAN",
      hint: "Upload the proprietor's PAN card. For a sole proprietorship, this is the business PAN.",
      required: true,
    },
    {
      kind: "incorporation" as const,
      label: "Business registration proof",
      hint: "Optional: FSSAI, shop establishment, Udyam, trade licence, or another registration proof.",
      required: false,
    },
    {
      ...KINDS[2],
      required: false,
    },
  ];
}

export default function DocumentUpload({
  businessType,
  staged,
  onChange,
}: {
  businessType: BusinessType;
  staged: Record<string, StagedDocument>;
  onChange: (next: Record<string, StagedDocument>) => void;
}) {
  const [busy, setBusy] = useState<DocumentKind | null>(null);
  const [error, setError] = useState<string | null>(null);

  async function pick(kind: DocumentKind, file: File | null) {
    if (!file) return;
    setBusy(kind);
    setError(null);
    try {
      const result = await stageDocument(kind, file);
      onChange({ ...staged, [kind]: result });
    } catch (err) {
      setError(
        err instanceof ApiError
          ? err.message
          : "That upload did not go through.",
      );
    } finally {
      setBusy(null);
    }
  }

  return (
    <div className="space-y-4">
      <div>
        <h2 className="text-sm font-semibold">Business documents</h2>
        <p className="mt-1 text-sm text-neutral-600 dark:text-neutral-400">
          PDF or a clear photograph. These are stored privately and are not
          published anywhere.
        </p>
      </div>

      <div className="space-y-2.5">
        {rowsFor(businessType).map(({ kind, label, hint, required }) => {
          const done = staged[kind];
          return (
            <div
              key={kind}
              className="flex flex-wrap items-center gap-3 rounded-lg border border-black/10 p-3 dark:border-white/10"
            >
              <div className="min-w-0 flex-1">
                <p className="text-sm font-medium">
                  {label}
                  {required ? (
                    <span className="ml-1.5 text-xs font-normal text-red-600 dark:text-red-400">
                      required
                    </span>
                  ) : (
                    <span className="ml-1.5 text-xs font-normal text-neutral-500">
                      optional
                    </span>
                  )}
                </p>
                <p className="mt-0.5 text-xs text-neutral-500">
                  {done
                    ? `${done.filename ?? "Uploaded"} · ${Math.round(done.size_bytes / 1024)} KB`
                    : hint}
                </p>
              </div>

              {done ? (
                <span className="text-sm text-green-700 dark:text-green-400">
                  ✓ Uploaded
                </span>
              ) : (
                <label className="cursor-pointer rounded-lg border border-black/15 px-3 py-1.5 text-sm font-medium dark:border-white/15">
                  {busy === kind ? "Uploading…" : "Choose file"}
                  <input
                    type="file"
                    accept="application/pdf,image/jpeg,image/png,image/heic,image/heif"
                    className="hidden"
                    disabled={busy !== null}
                    onChange={(e) => pick(kind, e.target.files?.[0] ?? null)}
                  />
                </label>
              )}
            </div>
          );
        })}
      </div>

      {error && (
        <p className="text-sm text-red-600 dark:text-red-400">{error}</p>
      )}
    </div>
  );
}

/** Which required documents are still missing. Named once so the wizard and
 *  the server cannot disagree about what "required" means. */
export function missingRequired(
  businessType: BusinessType,
  staged: Record<string, StagedDocument>,
): string[] {
  return rowsFor(businessType)
    .filter((k) => k.required && !staged[k.kind])
    .map((k) => k.label);
}
