/**
 * The waiting state, everywhere in the product that waits.
 *
 * A server component with no state of its own — the whole thing is two spans
 * and a stylesheet (`globals.css`, "brand, loading"), so it costs nothing to
 * render inside a `loading.tsx` that Next prefetches.
 *
 * ⚠️ IT PAINTS IN `currentColor` AND SETS NO COLOUR ITSELF. That is what lets
 * one component serve the landing page's silver-on-paper and the console's
 * neutral foreground without a theme prop: it inherits whatever ink the
 * surface already uses, and a surface added later is correct without being
 * told. A caller that wants it dimmer should set `text-…` on a wrapper rather
 * than reach into these classes.
 *
 * ⚠️ `aria-hidden`, AND THE LABEL IS THE CALLER'S JOB. The mark is decorative;
 * what a screen reader needs is the fact that the region is busy, which is a
 * property of the thing being waited on rather than of the logo. Callers that
 * replace a whole page put `role="status"` on the wrapper — see `/home`.
 */
export default function BrandSpinner({
  /** Overrides the responsive clamp both pieces share, so they stay aligned. */
  size,
  className = "",
}: {
  size?: number | string;
  className?: string;
}) {
  return (
    <div
      aria-hidden="true"
      className={`flex flex-col items-center gap-5 ${className}`}
      style={
        size === undefined
          ? undefined
          : ({
              "--nokvo-load-size":
                typeof size === "number" ? `${size}px` : size,
            } as React.CSSProperties)
      }
    >
      <span className="nokvo-load-mark" />
      <span className="nokvo-load-rule" />
    </div>
  );
}
