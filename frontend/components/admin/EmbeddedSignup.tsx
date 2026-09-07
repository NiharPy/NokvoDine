"use client";

import { useEffect, useRef, useState } from "react";

import { getSignupConfig, type SignupConfig } from "@/lib/api";
import { startFacebookLogin, useFacebookSdk } from "@/lib/fb";

/**
 * Meta's Embedded Signup, run by a rep with the owner sitting beside them.
 *
 * THREE THINGS HERE ARE EASY TO GET WRONG AND EXPENSIVE TO DISCOVER.
 *
 * 1. `FB.login` must be called SYNCHRONOUSLY inside the click handler. Any
 *    `await` before it — fetching config, checking state — and the browser
 *    treats the popup as unrequested and blocks it. That failure appears in
 *    front of a customer, so the config is loaded on mount and the handler
 *    does nothing but call. That rule, and the SDK loading it depends on, now
 *    live in `lib/fb.ts` and are shared with console sign-in — one copy, so a
 *    fix cannot land on only one of the two.
 *
 * 2. The `waba_id` and `phone_number_id` this captures are HINTS. They arrive
 *    in the browser, on a machine belonging to NOKVO rather than to the
 *    restaurant, and the server derives the real values from the token itself
 *    — these only ever narrow a choice, never introduce one.
 *
 * 3. The popup returns a code only to a page whose domain is in the app's
 *    Allowed Domains and Valid OAuth Redirect URIs, HTTPS only. `localhost`
 *    does not work. That is an App Dashboard setting, not something this
 *    component can compensate for.
 *
 * 4. `featureType` opts the flow into COEXISTENCE, so an owner whose number is
 *    already on the WhatsApp Business app can connect it instead of being told
 *    to delete their account. Which path they took is NOT taken from the
 *    browser — the server derives it from the number's `platform_type`, the
 *    same rule that governs the WABA id.
 */

type SessionInfo = {
  waba_id?: string;
  phone_number_id?: string;
  event?: string;
  current_step?: string;
};

export default function EmbeddedSignup({
  restaurantName,
  onCode,
  disabled,
}: {
  restaurantName: string;
  onCode: (code: string, hints: SessionInfo) => void;
  disabled?: boolean;
}) {
  const [config, setConfig] = useState<SignupConfig | null>(null);
  const [cancelledAt, setCancelledAt] = useState<string | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const sdkLoaded = useFacebookSdk();

  // Written from a listener, read inside the FB callback. A ref rather than
  // state because the callback closes over whatever it captured at click time,
  // and the session info arrives after that.
  const hints = useRef<SessionInfo>({});

  useEffect(() => {
    let active = true;
    getSignupConfig()
      .then((next) => active && setConfig(next))
      .catch(() => active && setProblem("Could not load the signup settings."));
    return () => {
      active = false;
    };
  }, []);

  useEffect(() => {
    function onMessage(event: MessageEvent) {
      if (!event.origin.endsWith("facebook.com")) return;
      try {
        const parsed = JSON.parse(event.data);
        if (parsed.type !== "WA_EMBEDDED_SIGNUP") return;
        hints.current = { ...hints.current, ...(parsed.data ?? {}) };
        if (parsed.data?.event === "CANCEL") {
          setCancelledAt(parsed.data.current_step ?? "an earlier step");
        }
      } catch {
        // Facebook posts other, non-JSON messages through this channel.
      }
    }
    window.addEventListener("message", onMessage);
    return () => window.removeEventListener("message", onMessage);
  }, []);

  function launch() {
    // NOTHING AWAITS BEFORE THIS CALL. See the note at the top, and `lib/fb.ts`.
    if (!config) return;

    setCancelledAt(null);
    setProblem(null);
    hints.current = {};

    startFacebookLogin(
      config,
      {
        config_id: config.config_id,
        response_type: "code",
        override_default_response_type: true,
        extras: {
          setup: {},
          // COEXISTENCE, and it is why most real restaurants can onboard at
          // all. A working kitchen already has WhatsApp on the counter phone,
          // and a number belongs to one WhatsApp account at a time — so the
          // plain flow asks an owner to DELETE the account they run their
          // business on. This flag adds a first screen offering "connect the
          // WhatsApp Business account you already have" alongside "start with
          // a new number", so the owner picks and neither case is shut out.
          //
          // An empty string here used to mean "no feature", which read like a
          // placeholder and was in fact the setting that made every
          // already-on-WhatsApp restaurant impossible to onboard.
          featureType: "whatsapp_business_app_onboarding",
          sessionInfoVersion: "3",
        },
      },
      (code) => {
        if (!code) {
          // ⚠️ THIS BRANCH CANNOT TELL YOU WHY, AND THAT IS META'S DOING, NOT
          // A SHORTCUT TAKEN HERE. Measured against the live app on 2026-09-08:
          // an owner cancelling and Meta refusing the domain outright BOTH give
          // the callback the identical `{authResponse: null, status:
          // "unknown"}`. There is no error field to read. Meta renders the
          // reason ("JSSDK unknown host domain") inside the popup, on
          // facebook.com, cross-origin — so the page it was opened from can
          // never see it. Do not "improve" this by inspecting the response.
          //
          // So the copy names both possibilities instead of asserting the
          // cheerful one. §92 exists because this said "you can start again"
          // while the real answer was an App Dashboard setting no amount of
          // starting again would fix, and a rep could have retried all day.
          setProblem(
            "The signup didn't finish — either it was closed, or Meta refused " +
              "this domain. Nothing was saved. Try once more; if it fails again " +
              "the domain is not allow-listed on the Meta app, which is a " +
              "settings fix, not something retrying will solve.",
          );
          return;
        }
        onCode(code, hints.current);
      },
    );
  }

  const blocked = !config?.ready;

  return (
    <section className="rounded-xl border border-black/10 bg-white p-5 dark:border-white/10 dark:bg-neutral-900">
      <h2 className="text-sm font-semibold uppercase tracking-wide text-neutral-500">
        Connect WhatsApp
      </h2>

      {/* The hand-off. An owner typing their Meta password into somebody
          else's laptop is a trust moment, and the screen has to say plainly
          who is expected to type and what NOKVO can see. */}
      <div className="mt-4 rounded-lg border border-black/10 bg-black/[0.02] p-4 dark:border-white/10 dark:bg-white/[0.03]">
        <p className="text-base font-medium">
          Hand the laptop to the owner of {restaurantName}.
        </p>
        <p className="mt-2 max-w-prose text-sm text-neutral-600 dark:text-neutral-400">
          You&apos;ll sign in to <strong>your own</strong> Facebook account and
          choose your WhatsApp Business account. NOKVO staff can&apos;t see your
          password, and nothing is saved until you finish.
        </p>
        {/* Said out loud because it is the question every owner asks, and the
            answer is the reason they can say yes. Without coexistence the
            honest answer was "yes, you have to delete it first". */}
        <p className="mt-2 max-w-prose text-sm text-neutral-600 dark:text-neutral-400">
          Already using WhatsApp for the shop?{" "}
          <strong>Keep it.</strong> Choose &ldquo;connect an existing
          account&rdquo; on the first screen — you carry on replying from your
          phone exactly as now, and nothing is deleted.
        </p>
      </div>

      {problem && (
        <p
          role="alert"
          className="mt-4 rounded-lg border border-red-500/30 bg-red-500/10 px-3 py-2 text-sm text-red-700 dark:text-red-300"
        >
          {problem}
        </p>
      )}

      {cancelledAt && (
        <p className="mt-4 rounded-lg border border-amber-500/30 bg-amber-500/10 px-3 py-2 text-sm text-amber-700 dark:text-amber-300">
          The owner stopped at: <strong>{cancelledAt}</strong>. Start again and
          pick up from there.
        </p>
      )}

      {blocked && config && (
        <p className="mt-4 rounded-lg border border-amber-500/30 bg-amber-500/10 px-3 py-2 text-sm text-amber-700 dark:text-amber-300">
          Signup isn&apos;t configured on the server — WHATSAPP_APP_ID or
          WHATSAPP_SIGNUP_CONFIG_ID is unset. Nothing here will work until it
          is.
        </p>
      )}

      <button
        onClick={launch}
        disabled={disabled || blocked || !sdkLoaded}
        className="mt-5 rounded-lg bg-neutral-900 px-4 py-2 text-sm font-medium text-white transition hover:bg-neutral-700 disabled:opacity-50 dark:bg-white dark:text-neutral-900 dark:hover:bg-neutral-200"
      >
        {sdkLoaded ? "Start WhatsApp signup" : "Loading Meta…"}
      </button>
    </section>
  );
}
