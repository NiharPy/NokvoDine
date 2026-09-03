"use client";

import { useEffect, useState } from "react";

/**
 * Loading Google Identity Services, and opening its popup without the
 * browser eating it.
 *
 * SAME LESSON AS `lib/fb.ts`, ONE MORE TIME. That file learned it in front of
 * customers and wrote it down; this is the identical rule for a different
 * SDK, and two copies of a rule are two chances to fix a bug in only one.
 *
 * THE RULE: the code request must be started SYNCHRONOUSLY from the click
 * handler. Any `await` in between — fetching config, checking a flag — and
 * the popup is no longer attributable to a user gesture, so the browser
 * blocks it. `startGoogleLogin` below is not async and does not fetch;
 * config is loaded on mount, exactly as `FacebookButton.tsx` already does.
 */

const SDK_SRC = "https://accounts.google.com/gsi/client";
const SDK_ID = "google-identity-services";

declare global {
  interface Window {
    google?: {
      accounts: {
        oauth2: {
          initCodeClient: (config: {
            client_id: string;
            scope: string;
            ux_mode: "popup";
            callback: (response: { code?: string; error?: string }) => void;
            // ⚠️ NOT OPTIONAL IN PRACTICE. See `startGoogleLogin` below.
            error_callback?: (error: {
              type?: string;
              message?: string;
            }) => void;
          }) => { requestCode: () => void };
        };
      };
    };
  }
}

/** True once `window.google` exists and can be called. */
export function useGoogleSdk(): boolean {
  const [ready, setReady] = useState(false);

  useEffect(() => {
    let active = true;
    const done = () => active && setReady(true);

    if (window.google) {
      done();
      return;
    }

    // Keyed by id so two components mounting together share one script tag
    // rather than racing to append two — same reasoning as `useFacebookSdk`.
    const existing = document.getElementById(SDK_ID) as HTMLScriptElement | null;
    if (existing) {
      existing.addEventListener("load", done);
      return () => {
        active = false;
        existing.removeEventListener("load", done);
      };
    }

    const script = document.createElement("script");
    script.id = SDK_ID;
    script.src = SDK_SRC;
    script.async = true;
    script.defer = true;
    script.addEventListener("load", done);
    document.body.appendChild(script);

    // NOT removed on unmount, for the same reason `useFacebookSdk` leaves its
    // tag in place: it is a shared, idempotent global, and tearing it down
    // mid-popup would strand that popup with no SDK to call back into.
    return () => {
      active = false;
      script.removeEventListener("load", done);
    };
  }, []);

  return ready;
}

export type GoogleAppConfig = {
  client_id: string;
  scope: string;
};

/**
 * Open Google's popup. Call this straight from a click handler, never after
 * an `await`, and read the top of this file before changing that.
 *
 * `onResult` receives the authorization code, or null when the popup was
 * closed or Google refused — which is not an error worth shouting about,
 * since nothing has happened yet and the person can simply press the button
 * again.
 */
export function startGoogleLogin(
  config: GoogleAppConfig,
  onResult: (code: string | null) => void,
): void {
  if (!window.google) {
    onResult(null);
    return;
  }

  // ⚠️ `error_callback` IS LOAD-BEARING, AND ITS ABSENCE IS SILENT.
  //
  // GIS does NOT deliver "the popup closed" to `callback` as a response with
  // no `code` — it routes every non-delivery to `error_callback` instead
  // (`{type: "popup_closed"}`, and the same for a blocked popup or a failed
  // handshake). With no `error_callback` passed, `callback` simply never
  // fires: `onResult` never runs, so neither `onCode` NOR the `dismissed`
  // notice below it runs, and the button sits there having done nothing at
  // all. A sign-in that fails visibly is a bug report; one that fails in
  // total silence is a person concluding the product is broken.
  //
  // `response.code ?? null` above stays as the belt to this braces — GIS can
  // also hand `callback` an error response — but it was never reachable for
  // the closed-popup case that `GoogleButton`'s notice was written for.
  const client = window.google.accounts.oauth2.initCodeClient({
    client_id: config.client_id,
    scope: config.scope,
    ux_mode: "popup",
    callback: (response) => onResult(response.code ?? null),
    error_callback: () => onResult(null),
  });

  client.requestCode();
}
