"use client";

import { useEffect, useRef, useState } from "react";

import {
  ApiError,
  addGalleryPhoto,
  getPhotos,
  removeCoverPhoto,
  removeGalleryPhoto,
  uploadCoverPhoto,
  type RestaurantPhotos,
} from "@/lib/api";

/**
 * The pictures a diner sees on this kitchen's `/dine` page.
 *
 * ⚠️ **THE PAGE THAT SHOWS THESE HAS EXISTED FOR MONTHS WITH NO WAY TO FILL
 * IT.** `Cover.tsx` has read `cover_image_url` since §64 and
 * `RestaurantPage.tsx` has drawn the gallery as "Inside <name>"; the only
 * writer was a staff-only PATCH taking a URL rather than a file. An owner with
 * a photograph on their phone had no path at all, so every real restaurant's
 * page fell through to `Cover.tsx`'s no-photograph tier.
 *
 * ⚠️ **THE COVER AND THE GALLERY ARE TWO CONTROLS, NOT ONE LIST WITH A STAR.**
 * `app/models/restaurant.py` argues it: the cover is the one picture a kitchen
 * is IDENTIFIED by, and folding it into a reorderable gallery makes a
 * restaurant's identity change because somebody dragged a photo. The card says
 * which is which rather than leaving an owner to guess what "first" means.
 *
 * Same conventions as the rest of this console: plain `useState`/`useEffect`,
 * no optimistic updates — every route returns the whole state, so the server's
 * answer is what renders.
 */
export default function PhotosCard() {
  const [photos, setPhotos] = useState<RestaurantPhotos | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const coverInput = useRef<HTMLInputElement>(null);
  const galleryInput = useRef<HTMLInputElement>(null);

  useEffect(() => {
    let active = true;
    getPhotos()
      .then((next) => active && setPhotos(next))
      .catch((err) => {
        if (!active) return;
        setError(
          err instanceof ApiError ? err.message : "Could not load your photos.",
        );
      });
    return () => {
      active = false;
    };
  }, []);

  /**
   * Every action goes through here, and every route answers with the whole
   * state — so nothing has to guess what changed.
   *
   * ⚠️ THE FILE INPUT IS CLEARED AFTERWARDS. Without it, picking the same file
   * twice fires no `change` event the second time, and an owner retrying a
   * failed upload gets no response at all.
   */
  async function run(
    what: string,
    action: () => Promise<RestaurantPhotos>,
    input?: HTMLInputElement | null,
  ) {
    setBusy(what);
    setError(null);
    try {
      setPhotos(await action());
    } catch (err) {
      setError(
        err instanceof ApiError ? err.message : "That did not go through.",
      );
    } finally {
      setBusy(null);
      if (input) input.value = "";
    }
  }

  if (!photos) {
    return (
      <section className="rounded-xl border border-black/10 p-5 dark:border-white/10">
        <p className="text-sm text-neutral-500">
          {error ?? "Loading your photos…"}
        </p>
      </section>
    );
  }

  const full = photos.gallery_slots_left === 0;

  return (
    <section className="rounded-xl border border-black/10 p-5 dark:border-white/10">
      <h2 className="text-sm font-semibold uppercase tracking-wide text-neutral-500">
        Photos
      </h2>
      <p className="mt-1 text-sm text-neutral-600 dark:text-neutral-400">
        What a diner sees on your page. Landscape photographs work best — they
        are shown wide.
      </p>

      {error && (
        <p role="alert" className="mt-3 text-sm text-red-700 dark:text-red-300">
          {error}
        </p>
      )}

      {/* ------------------------------------------------------- the cover */}
      <div className="mt-5">
        <h3 className="text-sm font-medium">Header image</h3>
        <p className="mt-0.5 text-xs text-neutral-500">
          The one picture your kitchen is known by — it heads your page and is
          what diners see in a list of restaurants.
        </p>

        {photos.cover_image_url ? (
          <div className="mt-3">
            {/* eslint-disable-next-line @next/next/no-img-element -- a CDN URL
                from our own bucket; `next/image` would need the host in
                `images.remotePatterns` and would rewrite a photo this card
                exists to show exactly as stored. */}
            <img
              src={photos.cover_image_url}
              alt="Your header image"
              className="aspect-[16/9] w-full max-w-md rounded-lg border border-black/10 object-cover dark:border-white/10"
            />
            <div className="mt-2 flex flex-wrap gap-2">
              <button
                type="button"
                onClick={() => coverInput.current?.click()}
                disabled={busy !== null}
                className="rounded-lg border border-black/15 px-3 py-1.5 text-sm transition hover:bg-black/5 disabled:opacity-50 dark:border-white/15 dark:hover:bg-white/5"
              >
                {busy === "cover" ? "Uploading…" : "Replace"}
              </button>
              <button
                type="button"
                onClick={() =>
                  run("cover-remove", removeCoverPhoto, coverInput.current)
                }
                disabled={busy !== null}
                className="rounded-lg px-3 py-1.5 text-sm text-neutral-500 transition hover:bg-black/5 hover:text-red-700 disabled:opacity-50 dark:hover:bg-white/5 dark:hover:text-red-300"
              >
                {busy === "cover-remove" ? "Removing…" : "Remove"}
              </button>
            </div>
          </div>
        ) : (
          <button
            type="button"
            onClick={() => coverInput.current?.click()}
            disabled={busy !== null}
            className="mt-3 flex aspect-[16/9] w-full max-w-md items-center justify-center rounded-lg border border-dashed border-black/20 text-sm text-neutral-500 transition hover:bg-black/[0.02] disabled:opacity-50 dark:border-white/20 dark:hover:bg-white/[0.03]"
          >
            {busy === "cover" ? "Uploading…" : "Add a header image"}
          </button>
        )}

        <input
          ref={coverInput}
          type="file"
          accept="image/jpeg,image/png,image/webp,image/heic,image/heif"
          className="hidden"
          onChange={(event) => {
            const file = event.target.files?.[0];
            if (file) {
              void run("cover", () => uploadCoverPhoto(file), event.target);
            }
          }}
        />
      </div>

      {/* ----------------------------------------------------- the gallery */}
      <div className="mt-6 border-t border-black/10 pt-5 dark:border-white/10">
        <div className="flex flex-wrap items-baseline justify-between gap-2">
          <h3 className="text-sm font-medium">More photos</h3>
          <span className="text-xs text-neutral-500">
            {photos.gallery_image_urls.length} of{" "}
            {photos.gallery_image_urls.length + photos.gallery_slots_left}
          </span>
        </div>
        <p className="mt-0.5 text-xs text-neutral-500">
          The room, the counter, the front, your people. Shown further down your
          page under &ldquo;A closer look&rdquo;.
        </p>

        {photos.gallery_image_urls.length > 0 && (
          <ul className="mt-3 grid grid-cols-2 gap-3 sm:grid-cols-3">
            {photos.gallery_image_urls.map((src, index) => (
              /* ⚠️ KEYED ON THE URL AND THE INDEX TOGETHER, matching
                 `RestaurantPage.tsx`. The server de-duplicates, but a key that
                 is only the URL would collide on any list that somehow held
                 one twice and React would drop a tile. */
              <li key={`${src}-${index}`} className="relative">
                {/* eslint-disable-next-line @next/next/no-img-element -- see
                    the cover above. */}
                <img
                  src={src}
                  alt={`Photo ${index + 1} of your restaurant`}
                  className="aspect-square w-full rounded-lg border border-black/10 object-cover dark:border-white/10"
                />
                <button
                  type="button"
                  onClick={() => run(src, () => removeGalleryPhoto(src))}
                  disabled={busy !== null}
                  aria-label={`Remove photo ${index + 1}`}
                  className="absolute right-1.5 top-1.5 rounded-md bg-black/60 px-2 py-1 text-xs font-medium text-white transition hover:bg-black/80 disabled:opacity-50"
                >
                  {busy === src ? "…" : "Remove"}
                </button>
              </li>
            ))}
          </ul>
        )}

        <button
          type="button"
          onClick={() => galleryInput.current?.click()}
          disabled={busy !== null || full}
          className="mt-3 rounded-lg border border-black/15 px-3 py-1.5 text-sm transition hover:bg-black/5 disabled:opacity-50 dark:border-white/15 dark:hover:bg-white/5"
        >
          {busy === "gallery"
            ? "Uploading…"
            : full
              ? "That's the most we can show"
              : "Add a photo"}
        </button>
        {full && (
          <p className="mt-2 text-xs text-neutral-500">
            Remove one to add another.
          </p>
        )}

        <input
          ref={galleryInput}
          type="file"
          accept="image/jpeg,image/png,image/webp,image/heic,image/heif"
          className="hidden"
          onChange={(event) => {
            const file = event.target.files?.[0];
            if (file) {
              void run("gallery", () => addGalleryPhoto(file), event.target);
            }
          }}
        />
      </div>
    </section>
  );
}
