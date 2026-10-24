"use client";

import { useEffect } from "react";

/**
 * Lifts the loading curtain once the display face has actually arrived.
 *
 * ⚠️ RENDERS NOTHING, AND OPERATES ON SERVER MARKUP — the same shape as
 * `Reveal`. The overlay itself lives in `(kitchens)/layout.tsx` so that it is
 * in the initial HTML: an overlay mounted by a client component appears only
 * after hydration, which is strictly later than the page it is supposed to be
 * covering. On a slow connection that version flashes a curtain over content
 * the reader had already started reading, which is worse than no curtain.
 *
 * ⚠️ AND IT CAN ONLY EVER SHORTEN THE WAIT, NEVER EXTEND IT. `.kitchen-loader`
 * carries its own dismissal animation, so the floor is CSS and the exit does
 * not depend on this file running at all. Everything below is an accelerator.
 */

/**
 * Why fonts, of all the things that could be waited on.
 *
 * This page's whole argument is typographic — Zen Old Mincho sets the display
 * line, and `preload: false` in the layout bought back 358 preload tags at the
 * cost of "a brief flash of the fallback on the display face". That flash is
 * precisely what a reader sees on arrival, and it is the one loading artefact
 * this page has. Covering exactly it is the only reason the curtain earns its
 * place; waiting on anything else would be theatre.
 */
export default function BrandLoader() {
  useEffect(() => {
    const curtain = document.getElementById("kitchen-loader");
    if (!curtain) return;

    let done = false;
    const lift = () => {
      if (done) return;
      done = true;
      curtain.setAttribute("data-done", "true");
    };

    // ⚠️ A FLOOR, NOT A DELAY. `document.fonts.ready` resolves immediately on a
    // warm cache, and a curtain that appears in the HTML and is gone 30ms
    // later is a flicker rather than a transition. 620ms is `--kitchen-dur` —
    // the page's own unit for "one movement" — so the shortest possible visit
    // still reads as a deliberate beat.
    const floor = new Promise<void>((resolve) => setTimeout(resolve, 620));

    // ⚠️ `fonts.ready` IS NOT GUARANTEED TO SETTLE. It hangs behind a font
    // request that never returns, which on a flaky connection is the exact
    // case a reader is most stuck. The race gives it a ceiling; past that the
    // fallback face is simply what the page opens in, which is what
    // `display: "swap"` already decided.
    const fonts = document.fonts
      ? Promise.race([
          document.fonts.ready,
          new Promise<void>((resolve) => setTimeout(resolve, 2200)),
        ])
      : Promise.resolve();

    let active = true;
    Promise.all([floor, fonts]).then(() => active && lift());

    return () => {
      active = false;
    };
  }, []);

  return null;
}
