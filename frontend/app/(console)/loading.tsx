import BrandSpinner from "@/components/BrandSpinner";

/**
 * What the operator sees while a console segment streams in.
 *
 * ⚠️ THIS RENDERS INSIDE `layout.tsx`, NOT OVER IT, which is the whole reason
 * it is a `loading.tsx` rather than another curtain. Next nests this in the
 * Suspense boundary around `page.tsx`, so `NavBar`, `NewOrderAlert` and
 * `BotOffBanner` stay mounted and interactive while it shows — and those three
 * are the pieces a kitchen must not lose for a moment mid-service. A full
 * screen overlay would hide an incoming order behind a logo.
 *
 * ⚠️ AND IT IS NOT THE LANDING PAGE'S CURTAIN. `/` waits on a typeface once,
 * on arrival; this waits on a route transition that happens all shift. The
 * mark is small, the ink is the console's own via `currentColor`, and there is
 * no fade-out to schedule — Next swaps it the moment the segment is ready.
 *
 * `min-h` keeps the content area from collapsing to the spinner's height and
 * snapping back when the page lands.
 */
export default function ConsoleLoading() {
  return (
    <div
      role="status"
      className="flex min-h-[50vh] items-center justify-center text-neutral-400"
    >
      <BrandSpinner size={56} />
      <span className="sr-only">Loading…</span>
    </div>
  );
}
