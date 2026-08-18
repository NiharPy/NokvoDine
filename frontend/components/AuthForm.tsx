"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useState } from "react";

import { ApiError, login, signup } from "@/lib/api";

// Mirrors the Pydantic rules in backend/app/schemas/auth.py. The server is
// still the authority; this only spares the user a round trip.
const NAME_PATTERN = /^[A-Za-z0-9._-]+$/;
const NAME_MIN = 3;
const NAME_MAX = 32;
const PASSWORD_MIN = 8;

type Mode = "login" | "signup";

const COPY = {
  login: {
    heading: "Sign in",
    subheading: "Welcome back.",
    submit: "Sign in",
    pending: "Signing in…",
    altPrompt: "Need an account?",
    altHref: "/signup",
    altLabel: "Create one",
    autoComplete: "current-password",
  },
  signup: {
    heading: "Create an account",
    subheading: "Pick a name and a password.",
    submit: "Create account",
    pending: "Creating…",
    altPrompt: "Already have an account?",
    altHref: "/login",
    altLabel: "Sign in",
    autoComplete: "new-password",
  },
} as const satisfies Record<Mode, Record<string, string>>;

function validate(mode: Mode, name: string, password: string): string | null {
  if (mode === "login") {
    if (!name.trim() || !password) return "Enter your name and password.";
    return null;
  }
  if (name.trim().length < NAME_MIN)
    return `Name must be at least ${NAME_MIN} characters.`;
  if (name.trim().length > NAME_MAX)
    return `Name must be at most ${NAME_MAX} characters.`;
  if (!NAME_PATTERN.test(name.trim()))
    return "Name can use letters, numbers, dots, hyphens and underscores only.";
  if (password.length < PASSWORD_MIN)
    return `Password must be at least ${PASSWORD_MIN} characters.`;
  return null;
}

export default function AuthForm({ mode }: { mode: Mode }) {
  const copy = COPY[mode];
  const router = useRouter();

  const [name, setName] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [pending, setPending] = useState(false);

  async function onSubmit(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();

    const problem = validate(mode, name, password);
    if (problem) {
      setError(problem);
      return;
    }

    setPending(true);
    setError(null);

    try {
      await (mode === "signup" ? signup : login)(name.trim(), password);
      router.push("/");
      router.refresh();
    } catch (err) {
      setError(
        err instanceof ApiError ? err.message : "Something went wrong. Try again.",
      );
      setPending(false);
    }
  }

  return (
    <main className="flex min-h-full flex-1 items-center justify-center px-4 py-12">
      <div className="w-full max-w-sm">
        <div className="mb-8 text-center">
          <p className="text-xs font-semibold uppercase tracking-[0.2em] text-neutral-500">
            NOKVO Dine
          </p>
          <h1 className="mt-3 text-2xl font-semibold tracking-tight">
            {copy.heading}
          </h1>
          <p className="mt-1 text-sm text-neutral-500">{copy.subheading}</p>
        </div>

        <form
          onSubmit={onSubmit}
          noValidate
          className="rounded-xl border border-black/10 bg-white p-6 shadow-sm dark:border-white/10 dark:bg-neutral-900"
        >
          {error && (
            <p
              role="alert"
              className="mb-5 rounded-lg border border-red-500/30 bg-red-500/10 px-3 py-2 text-sm text-red-700 dark:text-red-300"
            >
              {error}
            </p>
          )}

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
            autoFocus
            disabled={pending}
            className="mt-1.5 w-full rounded-lg border border-black/15 bg-transparent px-3 py-2 text-sm outline-none transition focus:border-neutral-500 focus:ring-2 focus:ring-neutral-500/20 disabled:opacity-60 dark:border-white/15"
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
            autoComplete={copy.autoComplete}
            disabled={pending}
            className="mt-1.5 w-full rounded-lg border border-black/15 bg-transparent px-3 py-2 text-sm outline-none transition focus:border-neutral-500 focus:ring-2 focus:ring-neutral-500/20 disabled:opacity-60 dark:border-white/15"
          />
          {mode === "signup" && (
            <p className="mt-1.5 text-xs text-neutral-500">
              At least {PASSWORD_MIN} characters.
            </p>
          )}

          <button
            type="submit"
            disabled={pending}
            className="mt-6 w-full rounded-lg bg-neutral-900 px-4 py-2.5 text-sm font-medium text-white transition hover:bg-neutral-700 disabled:opacity-60 dark:bg-white dark:text-neutral-900 dark:hover:bg-neutral-200"
          >
            {pending ? copy.pending : copy.submit}
          </button>
        </form>

        <p className="mt-6 text-center text-sm text-neutral-500">
          {copy.altPrompt}{" "}
          <Link href={copy.altHref} className="font-medium underline underline-offset-4">
            {copy.altLabel}
          </Link>
        </p>
      </div>
    </main>
  );
}
