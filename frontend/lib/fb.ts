"use client";

import { useEffect, useState } from "react";

/**
 * Loading Meta's JS SDK, and opening its popup without the browser eating it.
 *
 * ONE COPY OF A LESSON THAT COST REAL TIME. `components/admin/EmbeddedSignup.tsx`
 * learned this in front of customers and wrote it down; console sign-in needs
 * exactly the same handling, and two copies of a rule are two chances to fix a
 * bug in only one of them.
 *
 * THE RULE: `FB.login` must be reached SYNCHRONOUSLY from the click handler.
 * Any `await` in between — fetching config, checking a flag — and the popup is
 * no longer attributable to a user gesture, so the browser blocks it. That is
 * why `startFacebookLogin` below is not async, does not fetch, and does its
 * `FB.init` inline: init is synchronous, so it costs the gesture nothing, and
 * doing it at call time removes the ordering problem between "the SDK arrived"
 * and "the config arrived" entirely.
 */

const SDK_SRC = "https://connect.facebook.net/en_US/sdk.js";
const SDK_ID = "facebook-jssdk";

declare global {
  interface Window {
    FB?: {
      init: (options: Record<string, unknown>) => void;
      login: (
        callback: (response: { authResponse?: { code?: string } }) => void,
        options: Record<string, unknown>,
      ) => void;
    };
  }
}

/** True once `window.FB` exists and can be called. */
export function useFacebookSdk(): boolean {
  const [ready, setReady] = useState(false);

  useEffect(() => {
    let active = true;
    const done = () => active && setReady(true);

    if (window.FB) {
      done();
      return;
    }

    // Keyed by id so two components mounting together — a login form and an
    // account panel, say — share one script tag rather than racing to append
    // two and initialising the SDK twice.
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
    script.crossOrigin = "anonymous";
    script.addEventListener("load", done);
    document.body.appendChild(script);

    // The tag is deliberately NOT removed on unmount. It is a shared,
    // idempotent global, and tearing it down while another component is
    // mid-popup would strand that popup with no SDK to call back into.
    return () => {
      active = false;
      script.removeEventListener("load", done);
    };
  }, []);

  return ready;
}

export type FacebookAppConfig = {
  app_id: string;
  graph_version: string;
};

/**
 * Open Meta's popup. Call this straight from a click handler, never after an
 * `await`, and read the top of this file before changing that.
 *
 * `onResult` receives the authorisation code, or null.
 *
 * ⚠️ NULL IS AS MUCH AS ANYONE CAN KNOW, so do not add a parameter for the
 * reason. Measured against the live app on 2026-09-08: an owner cancelling the
 * popup and Meta refusing the host domain outright BOTH deliver the identical
 * `{authResponse: null, status: "unknown"}` to this callback. Meta renders the
 * reason inside the popup, on facebook.com, cross-origin, so it is not
 * reachable from the opener at all. Callers must phrase their failure copy to
 * cover both cases; `components/admin/EmbeddedSignup.tsx` shows the wording and
 * README §92 shows what it cost to find out.
 */
export function startFacebookLogin(
  config: FacebookAppConfig,
  options: Record<string, unknown>,
  onResult: (code: string | null) => void,
): void {
  if (!window.FB) {
    onResult(null);
    return;
  }

  window.FB.init({
    appId: config.app_id,
    version: config.graph_version,
    xfbml: false,
    cookie: true,
  });

  window.FB.login(
    (response) => onResult(response?.authResponse?.code ?? null),
    options,
  );
}
