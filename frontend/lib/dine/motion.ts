"use client";

import { useCallback } from "react";

const pending = new Map<Element, () => void>();
const running = new Set<Animation>();
let observer: IntersectionObserver | undefined;
let media: MediaQueryList | undefined;

function mobileMotion() {
  if (!media) {
    media = window.matchMedia("(max-width: 760px) and (prefers-reduced-motion: no-preference)");
    media.addEventListener("change", () => {
      if (!media?.matches) {
        running.forEach(animation => animation.cancel());
        running.clear();
      }
    });
  }
  return media.matches;
}

/** One observer for all cards; no scroll listeners or React updates per frame. */
export function useMobileReveal<T extends HTMLElement>(delay = 0) {
  return useCallback((element: T | null) => {
    if (!element || !mobileMotion() || !element.animate || !window.IntersectionObserver) return;
    let animation: Animation | undefined;
    const reveal = () => {
      if (!mobileMotion()) return;
      animation = element.animate(
        [{ opacity: 0, transform: "translate3d(0, 18px, 0)" }, { opacity: 1, transform: "translate3d(0, 0, 0)" }],
        { duration: 520, delay: Math.min(delay, 120), easing: "cubic-bezier(0.22, 1, 0.36, 1)", fill: "backwards" },
      );
      running.add(animation);
      const current = animation;
      void current.finished.then(() => running.delete(current), () => running.delete(current));
    };
    if (!observer) {
      observer = new IntersectionObserver(entries => {
        entries.forEach(entry => {
          if (!entry.isIntersecting) return;
          const callback = pending.get(entry.target);
          pending.delete(entry.target);
          observer?.unobserve(entry.target);
          callback?.();
        });
      }, { threshold: 0.08 });
    }
    pending.set(element, reveal);
    observer.observe(element);
    return () => {
      observer?.unobserve(element);
      pending.delete(element);
      animation?.cancel();
      if (!pending.size) { observer?.disconnect(); observer = undefined; }
    };
  }, [delay]);
}
