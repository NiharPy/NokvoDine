"use client";

import Link from "next/link";
import { useEffect, useRef } from "react";

import { NokvoLockup } from "@/components/Logo";

/**
 * The fixed header. It draws no hairline until the page has moved under it —
 * a bar with a rule on it at rest reads as chrome, and the first screen is
 * meant to read as one composition.
 *
 * ⚠️ THE FLAG IS A DATA ATTRIBUTE SET FROM A REF, NOT REACT STATE. This fires
 * on every scroll frame, and a `useState` here would re-render the whole
 * header on each one. The attribute is styled in `globals.css`.
 */
export default function TopBar() {
  const bar = useRef<HTMLElement>(null);

  useEffect(() => {
    let ticking = false;
    const onScroll = () => {
      if (ticking) return;
      ticking = true;
      requestAnimationFrame(() => {
        bar.current?.setAttribute("data-stuck", String(window.scrollY > 24));
        ticking = false;
      });
    };
    window.addEventListener("scroll", onScroll, { passive: true });
    onScroll();
    return () => window.removeEventListener("scroll", onScroll);
  }, []);

  return (
    <header ref={bar} className="kitchen-bar fixed inset-x-0 top-0 z-20">
      <div className="mx-auto flex max-w-[1200px] items-center justify-between gap-4 px-[var(--kitchen-gut)] py-4">
{/* ⚠️ NOT AN `<h1>`, THOUGH `app/(dine)/page.tsx` WRAPS THE SAME ARTWORK IN
            ONE. There the lockup IS the page's heading; here the heading is the
            hero line below, and a second `<h1>` would leave a screen reader
            with two competing titles for one document.

            The artwork is silver-on-transparent, drawn for a dark ground, and
            `nokvo-art` in `globals.css` inverts it on a light one — which is
            what makes it safe on this page, whose ground flips with the
            reader's theme. */}
        <div className="flex items-center gap-3">
          <NokvoLockup style={{ height: 17 }} />
          <span className="hidden text-[0.665rem] font-medium tracking-[0.19em] text-kitchen-ink-3 uppercase sm:inline">
            for kitchens
          </span>
        </div>

        <nav className="flex items-center gap-6">
          {/* The diner-facing marketplace. A restaurant owner reading this page
              wants to see the thing their kitchen would appear in, and it is
              the most persuasive object we have. `next/link` because it is a
              route in this app, not an outbound URL. */}
          <Link
            href="/dine"
            className="kitchen-focus hidden text-[0.82rem] font-medium text-kitchen-ink-3 transition-colors duration-300 hover:text-kitchen-ink sm:inline"
          >
            The marketplace
          </Link>
          <a
            href="#apply"
            className="kitchen-focus border-b border-kitchen-hairline-2 pb-1 text-[0.82rem] font-medium text-kitchen-ink-2 transition-colors duration-300 hover:border-kitchen-ink hover:text-kitchen-ink"
          >
            Join the network
          </a>
        </nav>
      </div>
    </header>
  );
}
