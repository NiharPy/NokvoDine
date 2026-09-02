"use client";

import { NokvoLockup } from "@/components/Logo";
import { useRouter } from "next/navigation";
import { useEffect, useState } from "react";

import {
  ApiError,
  login,
  requestWhatsAppCode,
  verifyWhatsAppCode,
  whatsappLoginConfig,
} from "@/lib/api";

/**
 * Signing in. One screen, two audiences, two completely different doors.
 *
 * RESTAURANT OWNERS GET A CODE ON WHATSAPP. `restaurants.owner_phone` was
 * captured for exactly this — the rep records the owner's number at the table
 * — and it is the only sign-in this Meta app can actually offer: its Facebook
 * Login for Business configurations may only request business permissions, so
 * there is no identity-only Facebook login to build (README §42). Which is
 * just as well, because a code on the platform the product already lives on
 * beats a Facebook popup on a phone.
 *
 * NOKVO STAFF KEEP A PASSWORD, in a drawer that starts closed. They are the
 * people who fix a broken deployment, and an owner landing here should not
 * find a password field waiting — filling it in can only end in a 403 that
 * reads like a rejection of them rather than of the method.
 *
 * THE PHONE STEP NEVER FAILS, and that is deliberate rather than sloppy. The
 * server answers identically for a known number, an unknown one and a delivery
 * failure, because a different answer would turn this form into a way to
 * discover which phone numbers run restaurants on NOKVO.
 */

type Step = "phone" | "code";

export default function AuthForm() {
  const router = useRouter();

  const [step, setStep] = useState<Step>("phone");
  const [phone, setPhone] = useState("");
  const [code, setCode] = useState("");
  const [minutes, setMinutes] = useState(10);

  const [name, setName] = useState("");
  const [password, setPassword] = useState("");
  // ⚠️ A SEPARATE FIELD FROM THE WHATSAPP `code` ABOVE, deliberately. They are
  // both six digits arriving at a login form and they authenticate entirely
  // different things — one is a diner proving a phone number, the other is
  // staff proving a second factor. Sharing the state would have a half-typed
  // WhatsApp code submitted as an authenticator code.
  const [mfaCode, setMfaCode] = useState("");
  const [needsCode, setNeedsCode] = useState(false);

  const [error, setError] = useState<string | null>(null);
  const [pending, setPending] = useState(false);
  const [staffOpen, setStaffOpen] = useState(false);
  // Hidden when no approved template is configured: without one no code can be
  // delivered, and a form that accepts a number and sends nothing is the worst
  // available failure.
  const [available, setAvailable] = useState(true);

  useEffect(() => {
    let active = true;
    whatsappLoginConfig()
      .then((c) => active && setAvailable(c.ready))
      .catch(() => active && setAvailable(false));
    return () => {
      active = false;
    };
  }, []);

  function land() {
    router.push("/");
    router.refresh();
  }

  function failed(err: unknown) {
    setError(
      err instanceof ApiError ? err.message : "Something went wrong. Try again.",
    );
    setPending(false);
  }

  async function sendCode(event: React.FormEvent) {
    event.preventDefault();
    if (phone.replace(/\D/g, "").length < 8) {
      setError("Enter the phone number with its country code.");
      return;
    }
    setPending(true);
    setError(null);
    try {
      const { expires_in_minutes } = await requestWhatsAppCode(phone);
      setMinutes(expires_in_minutes);
      setStep("code");
      setPending(false);
    } catch (err) {
      failed(err);
    }
  }

  async function submitCode(event: React.FormEvent) {
    event.preventDefault();
    setPending(true);
    setError(null);
    try {
      await verifyWhatsAppCode(phone, code);
      land();
    } catch (err) {
      failed(err);
    }
  }

  async function staffSignIn(event: React.FormEvent) {
    event.preventDefault();
    if (!name.trim() || !password) {
      setError("Enter your name and password.");
      return;
    }
    if (needsCode && !mfaCode.trim()) {
      setError("Enter the code from your authenticator app.");
      return;
    }
    setPending(true);
    setError(null);
    try {
      await login(name.trim(), password, needsCode ? mfaCode.trim() : undefined);
      land();
    } catch (err) {
      // 428 means the password was RIGHT and one more thing is needed. It is
      // deliberately not a 401, so it must not be shown as one: the password
      // field stays filled and the form grows a code field instead.
      if (err instanceof ApiError && err.status === 428) {
        setNeedsCode(true);
        setError(null);
        setPending(false);
        return;
      }
      // A wrong code is a 401 like a wrong password, but the person is already
      // past the password — clearing the code alone is what they expect.
      if (needsCode) setMfaCode("");
      failed(err);
    }
  }

  const field =
    "mt-1.5 w-full rounded-lg border border-black/15 bg-transparent px-3 py-2 text-sm outline-none transition focus:border-neutral-500 focus:ring-2 focus:ring-neutral-500/20 disabled:opacity-60 dark:border-white/15";

  return (
    <main className="flex min-h-full flex-1 items-center justify-center px-4 py-12">
      <div className="w-full max-w-sm">
        <div className="mb-8 text-center">
          <NokvoLockup className="mx-auto" style={{ height: 20 }} />
          <h1 className="mt-3 text-2xl font-semibold tracking-tight">Sign in</h1>
          <p className="mt-1 text-sm text-neutral-500">
            {step === "phone"
              ? "We'll send a code to your WhatsApp."
              : `Sent to ${phone}. It expires in ${minutes} minutes.`}
          </p>
        </div>

        {error && (
          <p
            role="alert"
            className="mb-5 rounded-lg border border-red-500/30 bg-red-500/10 px-3 py-2 text-sm text-red-700 dark:text-red-300"
          >
            {error}
          </p>
        )}

        <div className="rounded-xl border border-black/10 bg-white p-6 shadow-sm dark:border-white/10 dark:bg-neutral-900">
          {!available ? (
            <p className="text-sm text-neutral-600 dark:text-neutral-400">
              WhatsApp sign-in isn&apos;t set up on this server yet, so
              restaurant accounts can&apos;t sign in. NOKVO staff can still use
              the form below.
            </p>
          ) : step === "phone" ? (
            <form onSubmit={sendCode} noValidate>
              <label htmlFor="phone" className="block text-sm font-medium">
                Your WhatsApp number
              </label>
              <input
                id="phone"
                name="phone"
                type="tel"
                value={phone}
                onChange={(e) => setPhone(e.target.value)}
                autoComplete="tel"
                inputMode="tel"
                autoFocus
                disabled={pending}
                placeholder="+91 75696 72503"
                className={`${field} tabular-nums`}
              />
              <p className="mt-1.5 text-xs text-neutral-500">
                The number your NOKVO rep recorded when they set you up — yours,
                not the shop&apos;s counter phone.
              </p>
              <button
                type="submit"
                disabled={pending}
                className="mt-6 w-full rounded-lg bg-neutral-900 px-4 py-2.5 text-sm font-medium text-white transition hover:bg-neutral-700 disabled:opacity-60 dark:bg-white dark:text-neutral-900 dark:hover:bg-neutral-200"
              >
                {pending ? "Sending…" : "Send me a code"}
              </button>
            </form>
          ) : (
            <form onSubmit={submitCode} noValidate>
              <label htmlFor="code" className="block text-sm font-medium">
                The 6-digit code
              </label>
              <input
                id="code"
                name="code"
                type="text"
                value={code}
                onChange={(e) => setCode(e.target.value.replace(/\D/g, ""))}
                autoComplete="one-time-code"
                inputMode="numeric"
                maxLength={6}
                autoFocus
                disabled={pending}
                className={`${field} text-center text-lg tracking-[0.4em] tabular-nums`}
              />
              <button
                type="submit"
                disabled={pending || code.length < 4}
                className="mt-6 w-full rounded-lg bg-neutral-900 px-4 py-2.5 text-sm font-medium text-white transition hover:bg-neutral-700 disabled:opacity-60 dark:bg-white dark:text-neutral-900 dark:hover:bg-neutral-200"
              >
                {pending ? "Checking…" : "Sign in"}
              </button>
              <button
                type="button"
                disabled={pending}
                onClick={() => {
                  setStep("phone");
                  setCode("");
                  setError(null);
                }}
                className="mt-3 w-full text-center text-xs text-neutral-500 underline underline-offset-4"
              >
                Use a different number
              </button>
            </form>
          )}
        </div>

        {step === "phone" && available && (
          <p className="mt-3 text-center text-xs text-neutral-500">
            No account yet? Your NOKVO rep sets one up when they connect your
            WhatsApp — there is nothing to fill in here.
          </p>
        )}

        {/* THE STAFF DRAWER. Closed by default, and never auto-opened. */}
        <div className="mt-6">
          {!staffOpen ? (
            <button
              onClick={() => setStaffOpen(true)}
              className="mx-auto block text-xs text-neutral-500 underline underline-offset-4 hover:text-neutral-700 dark:hover:text-neutral-300"
            >
              NOKVO staff sign-in
            </button>
          ) : (
            <form
              onSubmit={staffSignIn}
              noValidate
              className="rounded-xl border border-black/10 bg-white p-6 shadow-sm dark:border-white/10 dark:bg-neutral-900"
            >
              <p className="mb-4 text-xs uppercase tracking-wide text-neutral-500">
                NOKVO staff
              </p>

              <label htmlFor="name" className="block text-sm font-medium">
                Name
              </label>
              <input
                id="name"
                name="name"
                type="text"
                value={name}
                onChange={(e) => setName(e.target.value)}
                autoComplete="username"
                autoCapitalize="none"
                spellCheck={false}
                disabled={pending}
                className={field}
              />

              <label htmlFor="password" className="mt-5 block text-sm font-medium">
                Password
              </label>
              <input
                id="password"
                name="password"
                type="password"
                value={password}
                onChange={(e) => setPassword(e.target.value)}
                autoComplete="current-password"
                disabled={pending}
                className={field}
              />

              {needsCode && (
                <>
                  <label
                    htmlFor="mfa-code"
                    className="mt-5 block text-sm font-medium"
                  >
                    Authenticator code
                  </label>
                  <input
                    id="mfa-code"
                    name="mfa-code"
                    // `text` with a numeric hint rather than `type="number"`,
                    // which strips leading zeros — and a TOTP code can start
                    // with one. `one-time-code` lets a password manager fill it.
                    type="text"
                    inputMode="numeric"
                    autoComplete="one-time-code"
                    value={mfaCode}
                    onChange={(e) => setMfaCode(e.target.value)}
                    disabled={pending}
                    autoFocus
                    className={field}
                  />
                  <p className="mt-2 text-xs text-neutral-500">
                    Six digits from your authenticator app, or one of your
                    recovery codes.
                  </p>
                </>
              )}

              <button
                type="submit"
                disabled={pending}
                className="mt-6 w-full rounded-lg bg-neutral-900 px-4 py-2.5 text-sm font-medium text-white transition hover:bg-neutral-700 disabled:opacity-60 dark:bg-white dark:text-neutral-900 dark:hover:bg-neutral-200"
              >
                {pending ? "Signing in…" : needsCode ? "Verify" : "Sign in"}
              </button>
            </form>
          )}
        </div>
      </div>
    </main>
  );
}
