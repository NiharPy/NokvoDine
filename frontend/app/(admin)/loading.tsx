import BrandSpinner from "@/components/BrandSpinner";

/**
 * What staff see while an admin segment streams in.
 *
 * Separate from `(console)/loading.tsx` rather than hoisted to a shared one,
 * because a `loading.tsx` is a file convention tied to a segment: the two
 * route groups are siblings with no common ancestor but the root, and putting
 * one at the root would apply it to `/` as well — which already has its own
 * curtain in `(kitchens)/layout.tsx` and would get two loading states.
 *
 * ⚠️ `AdminGate` IS THE REASON THIS MATTERS MORE HERE THAN ON THE CONSOLE.
 * Several of these routes are dynamic (`/admin/restaurants/[id]`, its
 * `/connect` child), so the segment genuinely has to be fetched rather than
 * read from a prefetched static payload, and the wait is real.
 */
export default function AdminLoading() {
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
