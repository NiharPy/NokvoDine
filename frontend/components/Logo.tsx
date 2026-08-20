import Image from "next/image";

import lockup from "@/public/brand/nokvo-dine-lockup.png";
import mark from "@/public/brand/nokvo-mark.png";

/**
 * The NOKVO Dine brand artwork.
 *
 * Cropped from the supplied master to its own alpha bounds — the original is
 * 1080×540 with the lockup occupying 869×119 of it, so rendering the file
 * unmodified at any useful height leaves the artwork about a fifth the size
 * you asked for, floating in transparent padding.
 *
 * BOTH PIECES ARE DRAWN IN SILVER ON TRANSPARENT, i.e. for dark backgrounds.
 * `nokvo-art` (globals.css) inverts them on light surfaces, so a caller cannot
 * place the logo somewhere it silently disappears — which is what would happen
 * on the console's white header, where the near-white wordmark is invisible.
 *
 * Imported statically rather than by path string so Next reads the intrinsic
 * dimensions from the file itself: the height is set here and the width
 * follows from the real aspect ratio, and the two cannot drift if the artwork
 * is ever re-cut.
 */

type ArtProps = { className?: string; style?: React.CSSProperties };

/** Mark and wordmark together. 7.3:1 — give it width, not a square slot. */
export function NokvoLockup({ className = "", style }: ArtProps) {
  return (
    <Image
      src={lockup}
      alt="NOKVO Dine"
      priority
      style={style}
      className={`nokvo-art w-auto ${className}`}
    />
  );
}

/**
 * The mark alone — a rounded rectangle cut by the diagonal of the N. 1.6:1.
 *
 * `alt=""` and hidden from the accessibility tree everywhere it is used: it
 * sits beside an assistant answer and above a heading that already says
 * "NOKVO Dine", and a screen reader announcing the brand before every single
 * message is noise, not information.
 */
export function NokvoMark({ className = "", style }: ArtProps) {
  return (
    <Image
      src={mark}
      alt=""
      aria-hidden="true"
      style={style}
      className={`nokvo-art w-auto ${className}`}
    />
  );
}
