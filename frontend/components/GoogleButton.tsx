"use client";

import { useEffect, useState } from "react";

import { getGoogleConfig, type GoogleConfig } from "@/lib/api";
import { startGoogleLogin, useGoogleSdk } from "@/lib/google";

/**
 * "Continue with Google" — how NOKVO staff sign in now (README §74).
 *
 * ONE COMPONENT, LIKE `FacebookButton.tsx`, but Google is offered for staff
 * sign-in only — there is no linking flow the way Facebook has one, because
 * for staff this IS the credential rather than an additional proof.
 *
 * The popup mechanics — why `startGoogleLogin` is called without an `await`
 * in front of it — live in `lib/google.ts`. Read that before editing
 * `onClick`.
 */
export default function GoogleButton({
  label,
  onCode,
  disabled,
}: {
  label: string;
  onCode: (code: string) => void;
  disabled?: boolean;
}) {
  const [config, setConfig] = useState<GoogleConfig | null>(null);
  const [dismissed, setDismissed] = useState(false);
  const sdkReady = useGoogleSdk();

  // Loaded on mount, never inside the click handler — a fetch there would put
  // an `await` in front of the popup and the browser would block it.
  useEffect(() => {
    let active = true;
    getGoogleConfig()
      .then((next) => active && setConfig(next))
      .catch(() => {});
    return () => {
      active = false;
    };
  }, []);

  if (config && !config.ready) return null;

  const ready = Boolean(config?.ready) && sdkReady;

  return (
    <div>
      <button
        type="button"
        disabled={disabled || !ready}
        onClick={() => {
          if (!config) return;
          setDismissed(false);
          startGoogleLogin(config, (code) =>
            code ? onCode(code) : setDismissed(true),
          );
        }}
        className="flex w-full items-center justify-center gap-2.5 rounded-lg border border-black/15 bg-white px-4 py-2.5 text-sm font-medium text-neutral-800 transition hover:bg-black/5 disabled:opacity-60 dark:border-white/15 dark:bg-neutral-900 dark:text-neutral-100 dark:hover:bg-white/5"
      >
        <svg viewBox="0 0 24 24" aria-hidden className="h-4 w-4">
          <path
            fill="#4285F4"
            d="M23.52 12.27c0-.85-.08-1.66-.22-2.45H12v4.64h6.47a5.53 5.53 0 0 1-2.4 3.63v3h3.88c2.27-2.09 3.57-5.17 3.57-8.82Z"
          />
          <path
            fill="#34A853"
            d="M12 24c3.24 0 5.96-1.07 7.95-2.91l-3.88-3c-1.08.73-2.46 1.15-4.07 1.15-3.13 0-5.78-2.11-6.73-4.96H1.27v3.1A12 12 0 0 0 12 24Z"
          />
          <path
            fill="#FBBC05"
            d="M5.27 14.28A7.2 7.2 0 0 1 4.89 12c0-.79.14-1.56.38-2.28v-3.1H1.27A12 12 0 0 0 0 12c0 1.94.46 3.77 1.27 5.38l4-3.1Z"
          />
          <path
            fill="#EA4335"
            d="M12 4.75c1.76 0 3.34.6 4.58 1.79l3.44-3.44C17.95 1.19 15.24 0 12 0 7.31 0 3.26 2.69 1.27 6.62l4 3.1C6.22 6.86 8.87 4.75 12 4.75Z"
          />
        </svg>
        {ready ? label : "Loading Google…"}
      </button>

      {dismissed && (
        // Not an error: the popup was closed and nothing happened. Saying so
        // quietly beats a red alert for a person who simply changed their mind.
        <p className="mt-2 text-center text-xs text-neutral-500">
          That window closed before finishing. Nothing was saved.
        </p>
      )}
    </div>
  );
}
