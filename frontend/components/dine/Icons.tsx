/**
 * The icon set, inline.
 *
 * Deliberately not an icon package. Nine glyphs do not justify a dependency,
 * a tree-shaking config and a licence file, and inline paths inherit
 * `currentColor` and the surrounding font size for free — which is what makes
 * an icon sit on the same optical baseline as the text beside it.
 *
 * Every glyph is drawn on a 24×24 box with a 1.75 stroke so they read as one
 * family at the 16–18px they are actually used at.
 */

type IconProps = { className?: string };

function Svg({ className, children }: IconProps & { children: React.ReactNode }) {
  return (
    <svg
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth={1.75}
      strokeLinecap="round"
      strokeLinejoin="round"
      className={className}
      aria-hidden="true"
    >
      {children}
    </svg>
  );
}

export function ArrowUpIcon({ className }: IconProps) {
  return (
    <Svg className={className}>
      <path d="M12 19V5" />
      <path d="m5.5 11.5 6.5-6.5 6.5 6.5" />
    </Svg>
  );
}

/** Filled, not stroked: a stop control reads as a solid block at any size. */
export function StopIcon({ className }: IconProps) {
  return (
    <svg viewBox="0 0 24 24" fill="currentColor" className={className} aria-hidden="true">
      <rect x="7" y="7" width="10" height="10" rx="2.5" />
    </svg>
  );
}

export function CopyIcon({ className }: IconProps) {
  return (
    <Svg className={className}>
      <rect x="9" y="9" width="11" height="11" rx="2.5" />
      <path d="M15 5.5A2.5 2.5 0 0 0 12.5 3h-7A2.5 2.5 0 0 0 3 5.5v7A2.5 2.5 0 0 0 5.5 15" />
    </Svg>
  );
}

export function CheckIcon({ className }: IconProps) {
  return (
    <Svg className={className}>
      <path d="m4.5 12.5 5 5 10-11" />
    </Svg>
  );
}

export function RefreshIcon({ className }: IconProps) {
  return (
    <Svg className={className}>
      <path d="M3.5 12a8.5 8.5 0 0 1 14.6-5.9L21 9" />
      <path d="M21 4v5h-5" />
      <path d="M20.5 12a8.5 8.5 0 0 1-14.6 5.9L3 15" />
      <path d="M3 20v-5h5" />
    </Svg>
  );
}

export function PlusIcon({ className }: IconProps) {
  return (
    <Svg className={className}>
      <path d="M12 5v14M5 12h14" />
    </Svg>
  );
}

export function ChevronDownIcon({ className }: IconProps) {
  return (
    <Svg className={className}>
      <path d="m6 9.5 6 6 6-6" />
    </Svg>
  );
}

export function AlertIcon({ className }: IconProps) {
  return (
    <Svg className={className}>
      <circle cx="12" cy="12" r="9" />
      <path d="M12 7.5v5.5" />
      <path d="M12 16.4h.01" />
    </Svg>
  );
}

/**
 * The mark itself — a flame with the inner flame cut out of it.
 *
 * One path with `evenodd`, not two shapes: the hole lets the tile's gradient
 * through, so the mark is two-tone without a second fill to keep in sync with
 * the palette, and it stays legible down to the 16px it renders at inside the
 * thread.
 */
export function FlameGlyph({ className }: IconProps) {
  return (
    <svg viewBox="0 0 24 24" fill="currentColor" className={className} aria-hidden="true">
      <path
        fillRule="evenodd"
        clipRule="evenodd"
        d="M12.9 1.9c-.3 2.3.6 3.8 2.1 5.5 1.9 2.1 3.2 4 3.2 6.6a6.2 6.2 0 0 1-12.4 0c0-2 .7-3.7 2-5.2.1 1.2.5 2 1.3 2.6-.7-3.6.6-6.7 3.8-9.5Zm-.9 12.7c1.7 1 2.6 2 2.6 3.2a2.6 2.6 0 0 1-5.2 0c0-1.2.9-2.2 2.6-3.2Z"
      />
    </svg>
  );
}

/* --------------------------------------------------------- discovery cards */

/* Six more glyphs, still hand-drawn. The rationale at the top of this file —
   nine glyphs do not justify a dependency — holds at fifteen: `lucide-react`
   would be the sixth runtime dependency in a project that has five, for a set
   of shapes that fits on one screen. It stops holding somewhere north of
   twenty-five, and this is the note that will say so. */

export function ClockIcon({ className }: IconProps) {
  return (
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={1.75}
      strokeLinecap="round" strokeLinejoin="round" className={className} aria-hidden="true">
      <circle cx="12" cy="12" r="9" />
      <path d="M12 7v5l3 2" />
    </svg>
  );
}

export function MapPinIcon({ className }: IconProps) {
  return (
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={1.75}
      strokeLinecap="round" strokeLinejoin="round" className={className} aria-hidden="true">
      <path d="M20 10c0 5.2-6.4 10.6-7.4 11.4a1 1 0 0 1-1.2 0C10.4 20.6 4 15.2 4 10a8 8 0 1 1 16 0Z" />
      <circle cx="12" cy="10" r="2.6" />
    </svg>
  );
}

export function ChevronRightIcon({ className }: IconProps) {
  return (
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={1.75}
      strokeLinecap="round" strokeLinejoin="round" className={className} aria-hidden="true">
      <path d="m9 6 6 6-6 6" />
    </svg>
  );
}

export function ShareIcon({ className }: IconProps) {
  return (
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={1.75}
      strokeLinecap="round" strokeLinejoin="round" className={className} aria-hidden="true">
      <path d="M12 15V3m0 0L8.5 6.5M12 3l3.5 3.5" />
      <path d="M5 12v6a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2v-6" />
    </svg>
  );
}

/**
 * WhatsApp's own silhouette, filled rather than stroked.
 *
 * The one glyph here that must be RECOGNISED rather than merely read: it is
 * the promise that tapping leaves this page for a conversation the diner
 * already knows how to have. A generic speech bubble does not make that
 * promise, and the handoff is the entire product.
 */
export function WhatsAppGlyph({ className }: IconProps) {
  return (
    <svg viewBox="0 0 24 24" fill="currentColor" className={className} aria-hidden="true">
      <path d="M12.04 2c-5.46 0-9.9 4.44-9.9 9.9 0 1.75.46 3.45 1.32 4.95L2.05 22l5.3-1.38a9.86 9.86 0 0 0 4.69 1.19h.01c5.45 0 9.89-4.44 9.89-9.9A9.82 9.82 0 0 0 19.03 4.9 9.82 9.82 0 0 0 12.04 2Zm0 1.67c2.2 0 4.27.86 5.82 2.42a8.18 8.18 0 0 1 2.41 5.82c0 4.54-3.69 8.23-8.23 8.23a8.2 8.2 0 0 1-4.19-1.15l-.3-.18-3.12.82.83-3.05-.2-.31a8.16 8.16 0 0 1-1.25-4.36c0-4.54 3.69-8.24 8.23-8.24Zm-3.2 4.3c-.15 0-.4.06-.6.29-.21.22-.8.78-.8 1.9s.82 2.2.93 2.36c.12.15 1.6 2.44 3.88 3.42.54.24.96.38 1.29.48.54.18 1.04.15 1.43.09.43-.06 1.34-.55 1.53-1.08.19-.53.19-.98.13-1.08-.05-.09-.2-.15-.42-.26-.23-.11-1.35-.67-1.55-.74-.21-.08-.36-.12-.51.11-.15.23-.59.74-.72.89-.13.15-.27.17-.5.06-.22-.12-.95-.35-1.82-1.12-.67-.6-1.13-1.34-1.26-1.57-.13-.22-.01-.35.1-.46.1-.1.23-.27.34-.4.12-.14.15-.23.23-.38.07-.16.04-.29-.02-.4-.06-.12-.51-1.24-.7-1.7-.19-.44-.38-.38-.51-.39l-.44-.01Z" />
    </svg>
  );
}

export function ExternalLinkIcon({ className }: IconProps) {
  return (
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={1.75}
      strokeLinecap="round" strokeLinejoin="round" className={className} aria-hidden="true">
      <path d="M14 4h6v6" />
      <path d="M20 4 11 13" />
      <path d="M18 14v5a1.5 1.5 0 0 1-1.5 1.5H5A1.5 1.5 0 0 1 3.5 19V7.5A1.5 1.5 0 0 1 5 6h5" />
    </svg>
  );
}
