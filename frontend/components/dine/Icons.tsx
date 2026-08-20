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
