"use client";

/**
 * Loading the Maps JavaScript API, once per page.
 *
 * ⚠️ A SCRIPT TAG RATHER THAN AN NPM PACKAGE, DELIBERATELY. `@googlemaps/js-api-loader`
 * does exactly this in about eighty lines and pulls a runtime dependency into a
 * bundle that currently has seven of them. More to the point, Google's own
 * loader bootstrap is the documented contract and does not need to be kept in
 * step with a wrapper's release cycle. (`@types/google.maps` IS installed — it
 * is types-only and ships no code.)
 *
 * ⚠️ THE KEY ARRIVES AT RUNTIME, NOT AT BUILD TIME. `frontend/Dockerfile`
 * records why that matters: `NEXT_PUBLIC_*` is inlined into the bundle, so a
 * key delivered that way cannot be rotated without rebuilding this image. The
 * backend serves it from `GET /api/track/map-config` instead.
 */

/** The single in-flight (or settled) load. A second caller waits on the first
 *  rather than injecting a second script — the API complains loudly when it is
 *  loaded twice, and React in development mounts everything twice. */
let loading: Promise<typeof google.maps> | null = null;

/**
 * ⚠️ A REJECTED KEY DOES NOT FAIL THE SCRIPT — IT DRAWS A BROKEN MAP.
 *
 * This is the failure mode worth writing code for, because it is the one that
 * actually happens: a key that is wrong, expired, unbilled, restricted to
 * referrers that do not include a new preview domain, or has the Maps
 * JavaScript API disabled. Google's script loads with a 200, the map object is
 * created, `onerror` never fires — and then the tiles come back as a grey slab
 * with "For development purposes only" stamped diagonally across them and a
 * dialog that says the page cannot load Google Maps correctly.
 *
 * A diner waiting for dinner should not be shown that. `gm_authFailure` is the
 * documented hook Google calls in exactly this case, and it is what lets the
 * page fall back to the server-proxied static basemap — which needs no browser
 * key at all and is therefore unaffected by whatever is wrong with this one.
 *
 * It is a single global callback, so subscribers are kept in a set rather than
 * overwriting each other.
 */
const rejected = new Set<() => void>();
let authHooked = false;

export function onKeyRejected(listener: () => void): () => void {
  rejected.add(listener);

  if (!authHooked && typeof window !== "undefined") {
    authHooked = true;
    (window as unknown as Record<string, unknown>).gm_authFailure = () => {
      for (const notify of rejected) notify();
    };
  }

  return () => rejected.delete(listener);
}

export function loadGoogleMaps(key: string): Promise<typeof google.maps> {
  if (loading) return loading;

  loading = new Promise((resolve, reject) => {
    if (typeof window === "undefined") {
      reject(new Error("Maps cannot load on the server."));
      return;
    }

    // Already present — a fast refresh that kept the script but dropped this
    // module's state, or another part of the app that got there first.
    if (window.google?.maps?.Map) {
      resolve(window.google.maps);
      return;
    }

    const callback = "__nokvoMapsReady";
    (window as unknown as Record<string, unknown>)[callback] = () => {
      delete (window as unknown as Record<string, unknown>)[callback];
      resolve(window.google.maps);
    };

    const script = document.createElement("script");
    const params = new URLSearchParams({
      key,
      // The quarterly channel rather than `weekly` or `beta`: this map is
      // opened by diners on handsets we cannot test on, and an API change that
      // broke it would be discovered by somebody waiting for their dinner.
      v: "quarterly",
      loading: "async",
      callback,
    });
    script.src = `https://maps.googleapis.com/maps/api/js?${params}`;
    script.async = true;
    script.onerror = () => {
      // Cleared so a later mount can try again — a failed script load on a
      // moving phone is usually the signal, not the key.
      loading = null;
      reject(new Error("Could not load Google Maps."));
    };
    document.head.appendChild(script);
  });

  return loading;
}
