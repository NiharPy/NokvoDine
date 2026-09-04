"use client";

import { useEffect, useRef } from "react";

/**
 * The fixed light field and grain behind `/partners`, plus their parallax.
 *
 * ⚠️ THE PARALLAX IS A TRANSFORM ON A FIXED ELEMENT, NOT A BACKGROUND-POSITION
 * ANIMATION. `background-position` on a full-viewport gradient repaints the
 * whole layer every frame; a transform is composited. The difference is
 * visible on a mid-range Android, which is what a restaurant owner is reading
 * this on.
 *
 * The movement is deliberately small — 4.5% of the scroll. Enough that the
 * light does not feel painted onto the page, little enough that nobody
 * notices it happening, which is the whole intent.
 */
export default function Ambient() {
  const field = useRef<HTMLDivElement>(null);

  useEffect(() => {
    const reduced = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    if (reduced) return;

    let ticking = false;
    const onScroll = () => {
      if (ticking) return;
      ticking = true;
      requestAnimationFrame(() => {
        const node = field.current;
        if (node) {
          node.style.transform = `translate3d(0, ${(window.scrollY * -0.045).toFixed(2)}px, 0)`;
        }
        ticking = false;
      });
    };

    window.addEventListener("scroll", onScroll, { passive: true });
    return () => window.removeEventListener("scroll", onScroll);
  }, []);

  return (
    <>
      <div ref={field} className="kitchen-field" aria-hidden="true" />
      <div className="kitchen-grain" aria-hidden="true" />
    </>
  );
}
