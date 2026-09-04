"use client";

import { useEffect } from "react";

/**
 * Wires the reveals for everything on the page marked `data-reveal`.
 *
 * ⚠️ ONE OBSERVER FOR THE WHOLE PAGE, MOUNTED ONCE, RATHER THAN A WRAPPER
 * COMPONENT PER REVEALED ELEMENT. A wrapper would make every revealed heading
 * a client component and pull the page's copy — which is static text — across
 * the server/client boundary for no reason. This renders nothing; the markup
 * stays in the server component and only the behaviour is client-side.
 *
 * ⚠️ WHAT IS ALREADY ON SCREEN REVEALS ON LOAD, NOT ON SCROLL, AND THAT SPLIT
 * IS A BUG FIX RATHER THAN A FLOURISH. The observer runs with a negative
 * bottom margin so that a section announces itself just before it is fully in
 * view — which is right for a section being scrolled to, and wrong for the
 * first screen: at a 798px viewport the hero's own buttons sat at 718px,
 * BELOW the shrunk root's 702px edge, so the page's primary call to action
 * rendered at `opacity: 0` and stayed there for any reader who did not scroll.
 * Anything inside the real viewport at mount is therefore revealed as a load
 * sequence, and the observer is only given what is genuinely below the fold.
 */
export default function Reveal() {
  useEffect(() => {
    const targets = Array.from(
      document.querySelectorAll<HTMLElement>("[data-reveal]"),
    );
    if (targets.length === 0) return;

    const show = (el: HTMLElement) => el.setAttribute("data-shown", "true");

    const reduced = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    if (reduced || !("IntersectionObserver" in window)) {
      targets.forEach(show);
      return;
    }

    // Siblings inside one group arrive in sequence rather than together. 55ms
    // is short enough to read as one gesture and long enough to be a sequence.
    const seen = new Map<Element, number>();
    targets.forEach((el) => {
      const parent = el.parentElement;
      if (!parent) return;
      const index = seen.get(parent) ?? 0;
      seen.set(parent, index + 1);
      el.style.setProperty("--kitchen-delay", `${index * 55}ms`);
    });

    const onScreen = (el: HTMLElement) => el.getBoundingClientRect().top < window.innerHeight;

    // ⚠️ A FRAME LATER, NOT NOW. These elements are painted hidden by the
    // stylesheet and have never had another state; setting the attribute in
    // the same frame as the first paint lets the browser coalesce the two and
    // skip the transition entirely, so the hero would appear rather than
    // arrive.
    const raf = requestAnimationFrame(() => {
      targets.filter(onScreen).forEach(show);
    });

    const observer = new IntersectionObserver(
      (entries) => {
        entries.forEach((entry) => {
          if (!entry.isIntersecting) return;
          show(entry.target as HTMLElement);
          observer.unobserve(entry.target);
        });
      },
      { rootMargin: "0px 0px -12% 0px", threshold: 0.08 },
    );

    targets.filter((el) => !onScreen(el)).forEach((el) => observer.observe(el));

    return () => {
      cancelAnimationFrame(raf);
      observer.disconnect();
    };
  }, []);

  return null;
}
