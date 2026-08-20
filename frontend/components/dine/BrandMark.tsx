import { NokvoMark } from "@/components/Logo";

/**
 * The mark, at the sizes the dine surface uses it.
 *
 * A thin wrapper rather than a component of its own now that the real brand
 * artwork exists: it appears beside every assistant answer and above the empty
 * state, and those two want different heights but the same asset. Sized by
 * HEIGHT — the artwork is 1.6:1, so a square box would either crop it or leave
 * it swimming.
 */
export function BrandMark({
  size = 28,
  className = "",
}: {
  size?: number;
  className?: string;
}) {
  return <NokvoMark className={className} style={{ height: size }} />;
}
