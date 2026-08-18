"use client";

import Image from "next/image";
import { useRef, useState } from "react";

const ACCEPT = ["image/jpeg", "image/png", "image/webp"];
const MAX_BYTES = 5 * 1024 * 1024;

/**
 * Photo control for a menu item.
 *
 * Client-side checks here are for fast feedback only. The server re-validates
 * by actually decoding the file — a forged content-type gets through this and
 * is rejected there.
 */
export default function ImageUpload({
  imageUrl,
  onSelect,
  onRemove,
  busy,
  disabled,
  disabledHint,
}: {
  imageUrl: string | null;
  onSelect: (file: File) => void;
  onRemove: () => void;
  busy: boolean;
  disabled?: boolean;
  disabledHint?: string;
}) {
  const inputRef = useRef<HTMLInputElement>(null);
  const [dragging, setDragging] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);

  function take(file: File | undefined) {
    if (!file) return;
    if (!ACCEPT.includes(file.type)) {
      setProblem("Use a JPEG, PNG or WebP image.");
      return;
    }
    if (file.size > MAX_BYTES) {
      setProblem(`That image is ${(file.size / 1024 / 1024).toFixed(1)} MB — the limit is 5 MB.`);
      return;
    }
    setProblem(null);
    onSelect(file);
  }

  if (disabled) {
    return (
      <div className="rounded-lg border border-dashed border-black/15 px-4 py-8 text-center dark:border-white/15">
        <p className="text-sm text-neutral-500">{disabledHint}</p>
      </div>
    );
  }

  return (
    <div>
      <input
        ref={inputRef}
        type="file"
        accept={ACCEPT.join(",")}
        onChange={(e) => {
          take(e.target.files?.[0]);
          // Reset so re-picking the same file still fires onChange.
          e.target.value = "";
        }}
        className="hidden"
      />

      {imageUrl ? (
        <div className="relative overflow-hidden rounded-lg border border-black/10 dark:border-white/10">
          <div className="relative aspect-[4/3] w-full bg-black/5 dark:bg-white/5">
            <Image
              src={imageUrl}
              alt=""
              fill
              sizes="(max-width: 640px) 100vw, 400px"
              className="object-cover"
            />
          </div>
          <div className="flex gap-2 border-t border-black/10 p-2 dark:border-white/10">
            <button
              type="button"
              onClick={() => inputRef.current?.click()}
              disabled={busy}
              className="flex-1 rounded-lg border border-black/15 px-3 py-1.5 text-sm transition hover:bg-black/5 disabled:opacity-50 dark:border-white/15 dark:hover:bg-white/5"
            >
              {busy ? "Uploading…" : "Replace"}
            </button>
            <button
              type="button"
              onClick={onRemove}
              disabled={busy}
              className="rounded-lg px-3 py-1.5 text-sm text-red-600 transition hover:bg-red-500/10 disabled:opacity-50"
            >
              Remove
            </button>
          </div>
        </div>
      ) : (
        <button
          type="button"
          onClick={() => inputRef.current?.click()}
          onDragOver={(e) => {
            e.preventDefault();
            setDragging(true);
          }}
          onDragLeave={() => setDragging(false)}
          onDrop={(e) => {
            e.preventDefault();
            setDragging(false);
            take(e.dataTransfer.files?.[0]);
          }}
          disabled={busy}
          className={`flex aspect-[4/3] w-full flex-col items-center justify-center gap-2 rounded-lg border border-dashed transition disabled:opacity-50 ${
            dragging
              ? "border-neutral-500 bg-black/5 dark:bg-white/5"
              : "border-black/20 hover:border-neutral-500 dark:border-white/20"
          }`}
        >
          <span className="text-2xl text-neutral-400" aria-hidden>
            ⌷
          </span>
          <span className="text-sm text-neutral-500">
            {busy ? "Uploading…" : "Click or drop a photo"}
          </span>
          <span className="text-xs text-neutral-400">JPEG, PNG or WebP · up to 5 MB</span>
        </button>
      )}

      {problem && <p className="mt-2 text-sm text-red-600">{problem}</p>}
    </div>
  );
}
