"use client";

import { useEffect, useState } from "react";

import { ApiError, applyToJoin, joinOptions } from "@/lib/api";

/**
 * The join-the-network form. `POST /api/join`.
 *
 * ⚠️ THE VOLUME BANDS ARE FETCHED, NOT WRITTEN OUT HERE. `app/schemas/partner.py`
 * validates against a fixed vocabulary, and a hardcoded copy in this file is
 * the copy that goes stale — the failure is a 422 on whichever option nobody
 * happened to test. If the fetch fails the select is simply absent and the
 * rest of the form still submits, because the field is optional and a
 * restaurant that cannot say "20 – 60" is not a restaurant worth turning away.
 */

type Errors = Partial<Record<"restaurant_name" | "owner_name" | "phone" | "area", string>>;

const FIELD =
  "kitchen-focus w-full rounded-[3px] border border-kitchen-hairline bg-kitchen-field px-3.5 py-3 text-[0.92rem] leading-relaxed font-light text-kitchen-ink transition-colors duration-300 placeholder:text-kitchen-ink-3 hover:border-kitchen-hairline-2 aria-invalid:border-kitchen-ink-2 aria-invalid:bg-kitchen-paper-2";

const LABEL =
  "text-[0.665rem] font-medium tracking-[0.15em] text-kitchen-ink-2 uppercase";

export default function JoinForm() {
  const [bands, setBands] = useState<string[]>([]);
  const [errors, setErrors] = useState<Errors>({});
  const [failure, setFailure] = useState<string | null>(null);
  const [sending, setSending] = useState(false);
  const [sent, setSent] = useState(false);

  useEffect(() => {
    let live = true;
    joinOptions()
      .then((options) => {
        if (live) setBands(options.daily_orders);
      })
      .catch(() => {
        /* The select is optional. See the note at the top of this file. */
      });
    return () => {
      live = false;
    };
  }, []);

  async function onSubmit(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const data = new FormData(event.currentTarget);
    const value = (name: string) => String(data.get(name) ?? "").trim();

    const application = {
      restaurant_name: value("restaurant_name"),
      owner_name: value("owner_name"),
      phone: value("phone"),
      area: value("area"),
      cuisine: value("cuisine"),
      daily_orders: value("daily_orders"),
      notes: value("notes"),
    };

    // Checked here as well as on the server, and the server is the one that
    // decides. This exists so a mistyped number is answered before a round
    // trip, not so the backend can trust the browser.
    const found: Errors = {};
    if (!application.restaurant_name) {
      found.restaurant_name = "We need the name to look you up.";
    }
    if (!application.owner_name) found.owner_name = "Who should the rep ask for?";
    if (application.phone.replace(/\D/g, "").length < 10) {
      found.phone = "Ten digits, with or without +91.";
    }
    if (!application.area) found.area = "Which part of the city?";

    setErrors(found);
    if (Object.keys(found).length > 0) return;

    setFailure(null);
    setSending(true);
    try {
      await applyToJoin({
        ...application,
        cuisine: application.cuisine || undefined,
        daily_orders: application.daily_orders || undefined,
        notes: application.notes || undefined,
      });
      setSent(true);
    } catch (error) {
      setFailure(
        error instanceof ApiError
          ? error.message
          : "That didn't reach us. Please try again in a minute.",
      );
    } finally {
      setSending(false);
    }
  }

  if (sent) {
    return (
      <div className="flex max-w-[44ch] flex-col gap-4 py-4">
        <span
          className="grid size-10 place-items-center rounded-full border border-kitchen-ink-2 text-kitchen-ink"
          aria-hidden="true"
        >
          ✓
        </span>
        <h3 className="kitchen-display text-2xl">Thanks for your interest.</h3>
        <p className="font-light text-kitchen-ink-2">
          Our team will contact you on the WhatsApp number you shared to discuss
          your restaurant, answer your questions and help you get started.
        </p>
      </div>
    );
  }

  return (
    <form onSubmit={onSubmit} noValidate>
      <div className="grid grid-cols-1 gap-x-6 gap-y-5 sm:grid-cols-2">
        <Field
          name="restaurant_name"
          label="Restaurant name"
          placeholder="Spice Route Kitchen"
          autoComplete="organization"
          error={errors.restaurant_name}
        />
        <Field
          name="owner_name"
          label="Your name"
          placeholder="Who we should ask for"
          autoComplete="name"
          error={errors.owner_name}
        />
        <Field
          name="phone"
          label="Your WhatsApp number"
          placeholder="+91 "
          type="tel"
          inputMode="tel"
          autoComplete="tel"
          className="tabular-nums"
          error={errors.phone}
        />
        <Field
          name="area"
          label="Area"
          placeholder="Banjara Hills, Hyderabad"
          error={errors.area}
        />
        <Field
          name="cuisine"
          label="What you cook"
          placeholder="Hyderabadi, Chettinad, bakery…"
        />

        {bands.length > 0 ? (
          <div className="flex flex-col gap-2">
            <label className={LABEL} htmlFor="daily_orders">
              Orders on a normal day
            </label>
            <select id="daily_orders" name="daily_orders" className={FIELD}>
              <option value="">Roughly</option>
              {bands.map((band) => (
                <option key={band} value={band}>
                  {band}
                </option>
              ))}
            </select>
          </div>
        ) : null}

        <div className="flex flex-col gap-2 sm:col-span-2">
          <label className={LABEL} htmlFor="notes">
            Anything we should know{" "}
            <span className="font-light tracking-normal text-kitchen-ink-3 normal-case">
              — optional
            </span>
          </label>
          <textarea
            id="notes"
            name="notes"
            rows={3}
            maxLength={1000}
            placeholder="Own riders? Already on an aggregator? A second outlet?"
            className={`${FIELD} min-h-[5.5rem] resize-y`}
          />
        </div>
      </div>

      <div className="mt-8 flex flex-wrap items-center gap-6">
        <button
          type="submit"
          disabled={sending}
          className="kitchen-focus group inline-flex items-center gap-2.5 rounded-[3px] border border-kitchen-ink bg-kitchen-ink px-6 py-3 text-[0.86rem] font-medium tracking-wide text-kitchen-paper transition-opacity duration-300 hover:opacity-80 disabled:opacity-60"
        >
          {sending ? "Sending…" : "Contact me about Dine"}
          <span
            className="transition-transform duration-500 ease-out group-hover:translate-x-1"
            aria-hidden="true"
          >
            →
          </span>
        </button>
        <p
          className="max-w-[30ch] text-[0.76rem] leading-relaxed text-kitchen-ink-3"
          role={failure ? "alert" : undefined}
        >
          {failure ?? "We'll only ever use this to reach you about onboarding."}
        </p>
      </div>
    </form>
  );
}

function Field({
  name,
  label,
  error,
  className = "",
  ...input
}: {
  name: string;
  label: string;
  error?: string;
} & React.InputHTMLAttributes<HTMLInputElement>) {
  return (
    <div className="flex flex-col gap-2">
      <label className={LABEL} htmlFor={name}>
        {label}
      </label>
      <input
        id={name}
        name={name}
        aria-invalid={error ? true : undefined}
        aria-describedby={error ? `${name}-error` : undefined}
        className={`${FIELD} ${className}`}
        {...input}
      />
      {/* Reserved whether or not it is filled, so an error does not shove the
          field below it down the page as you tab through. */}
      <span
        id={`${name}-error`}
        className="flex min-h-4 items-center gap-2 text-[0.75rem] text-kitchen-ink-2"
      >
        {error ? (
          <>
            <span className="h-px w-2.5 shrink-0 bg-kitchen-ink" aria-hidden="true" />
            {error}
          </>
        ) : null}
      </span>
    </div>
  );
}
