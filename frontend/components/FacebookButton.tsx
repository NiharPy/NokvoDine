"use client";

import { useEffect, useState } from "react";

import { getFacebookConfig, type FacebookConfig } from "@/lib/api";
import { startFacebookLogin, useFacebookSdk } from "@/lib/fb";

/**
 * "Continue with Facebook", for signing in and for linking.
 *
 * ONE COMPONENT FOR BOTH because they are one act with two endings: Meta's
 * popup runs identically, and only what the caller does with the code differs.
 * The parent decides that in `onCode`; nothing about the popup changes.
 *
 * NOT `components/admin/EmbeddedSignup.tsx`, which is a different flow that
 * happens to use the same SDK. That one asks for authority over a business —
 * a WABA, a phone number, permissions NOKVO acts under afterwards. This asks
 * only who somebody is, with `public_profile`, and so needs no App Review and
 * no configuration id. Keeping them apart is what stops a sign-in button from
 * quietly acquiring business permissions because the two shared a file.
 *
 * The popup mechanics — why `startFacebookLogin` is called without an `await`
 * in front of it — live in `lib/fb.ts`. Read that before editing `onClick`.
 */
export default function FacebookButton({
  label,
  onCode,
  disabled,
  onUnavailable,
}: {
  label: string;
  onCode: (code: string) => void;
  disabled?: boolean;
  /** Told once, if the server has no Meta credentials configured. Lets a
   *  parent hide its "or" divider rather than fence off an empty space. */
  onUnavailable?: () => void;
}) {
  const [config, setConfig] = useState<FacebookConfig | null>(null);
  const [dismissed, setDismissed] = useState(false);
  const sdkReady = useFacebookSdk();

  // Loaded on mount, never inside the click handler: a fetch there would put
  // an `await` in front of the popup and the browser would block it.
  useEffect(() => {
    let active = true;
    getFacebookConfig()
      .then((next) => {
        if (!active) return;
        setConfig(next);
        if (!next.ready) onUnavailable?.();
      })
      .catch(() => active && onUnavailable?.());
    return () => {
      active = false;
    };
    // `onUnavailable` is a notification, not a dependency — re-running this on
    // every parent render would refetch the config on each keystroke.
    // eslint-disable-next-line react-hooks/exhaustive-deps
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
          startFacebookLogin(
            config,
            {
              scope: config.scope,
              response_type: "code",
              override_default_response_type: true,
            },
            (code) => (code ? onCode(code) : setDismissed(true)),
          );
        }}
        className="flex w-full items-center justify-center gap-2.5 rounded-lg bg-[#1877F2] px-4 py-2.5 text-sm font-medium text-white transition hover:bg-[#166FE5] disabled:opacity-60"
      >
        <svg viewBox="0 0 24 24" aria-hidden className="h-4 w-4 fill-current">
          <path d="M24 12.07C24 5.4 18.63 0 12 0S0 5.4 0 12.07C0 18.1 4.39 23.1 10.13 24v-8.44H7.08v-3.49h3.05V9.41c0-3.02 1.79-4.69 4.53-4.69 1.31 0 2.68.24 2.68.24v2.96h-1.51c-1.49 0-1.96.93-1.96 1.89v2.26h3.33l-.53 3.49h-2.8V24C19.61 23.1 24 18.1 24 12.07z" />
        </svg>
        {ready ? label : "Loading Facebook…"}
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
