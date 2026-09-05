"use client";

import { useState } from "react";

import ChipInput from "@/components/ChipInput";
import PlacesAutocomplete from "@/components/PlacesAutocomplete";

import {
  ApiError,
  type AdminRestaurantDetail,
  type AdminRestaurantInput,
} from "@/lib/api";
import { parseRupeesToPaise, paiseToRupeeInput } from "@/lib/money";

/**
 * Create and edit, one component.
 *
 * Follows `MenuItemDialog` deliberately: every numeric field is held as a
 * STRING, with `""` meaning unknown, and parsed only at submit. Holding them as
 * numbers means a half-typed "4" becomes 4 and a cleared field becomes 0 — and
 * 0 is a real delivery fee, so the form would silently make a claim the user
 * never made.
 *
 * ONE ERROR STRING at the top, not per-field. That is the console's idiom
 * everywhere; the only per-field validation in this app is on the dine surface
 * and uses `--dine-*` tokens that must not appear here.
 *
 * The rep is standing in a restaurant with the owner watching, so only `name`
 * is required and everything else is folded away. A form that demands a tax
 * rate before it will save is a form that gets abandoned mid-visit.
 */

/** Starting points, not a taxonomy — a kitchen may type anything.
 *
 *  Deliberately spans three different axes (what it cooks, when it serves,
 *  who it feeds) so the first thing a rep sees is that these are not a second
 *  cuisine field. */
const TAG_SUGGESTIONS = [
  "biryani",
  "tiffin",
  "late-night",
  "pure-veg",
  "family",
  "budget",
  "desserts",
  "north-indian",
  "south-indian",
  "chinese",
];

type Form = {
  name: string;
  slug: string;
  cuisine: string;
  hours: string;
  delivery_area: string;
  delivery_fee: string;
  min_order: string;
  tax_rate: string;
  prep_time_minutes: string;
  delivery_radius_km: string;
  // Set together, through the autocomplete picker only — see the "Location"
  // field below. Empty means "not set", same as every other numeric field
  // here.
  latitude: string;
  longitude: string;
  cover_image_url: string;
  // ⚠️ ALWAYS `GALLERY_SLOTS` LONG, EVEN WHEN EMPTY. A controlled input needs a
  // string at its index on every render; a sparse array gives it `undefined`,
  // React switches the input to uncontrolled, and the warning arrives three
  // fields away from the cause. Compacted on submit, not while typing.
  gallery_image_urls: string[];
  gstin: string;
  legal_name: string;
  registered_address: string;
  timezone: string;
  whatsapp_phone: string;
  owner_phone: string;
  support_name: string;
  support_email: string;
  // An array, unlike every other field here, because `ChipInput` owns the
  // editing and the API takes a list. Splitting a comma string at submit time
  // would re-implement the parsing `ChipInput` already does correctly.
  tags: string[];
};

function toForm(restaurant: AdminRestaurantDetail | null): Form {
  if (!restaurant) {
    return {
      name: "",
      slug: "",
      cuisine: "",
      hours: "",
      delivery_area: "",
      delivery_fee: "",
      min_order: "",
      tax_rate: "",
      prep_time_minutes: "",
      delivery_radius_km: "",
      latitude: "",
      longitude: "",
      cover_image_url: "",
      gallery_image_urls: emptyGallery(),
      gstin: "",
      legal_name: "",
      registered_address: "",
      timezone: "Asia/Kolkata",
      whatsapp_phone: "",
      owner_phone: "",
      support_name: "",
      support_email: "",
      tags: [],
    };
  }
  return {
    name: restaurant.name,
    slug: restaurant.slug,
    cuisine: restaurant.cuisine ?? "",
    hours: restaurant.hours ?? "",
    delivery_area: restaurant.delivery_area ?? "",
    delivery_fee: paiseToRupeeInput(restaurant.delivery_fee_paise),
    min_order: paiseToRupeeInput(restaurant.min_order_paise),
    tax_rate: String(restaurant.tax_rate),
    prep_time_minutes: String(restaurant.prep_time_minutes),
    cover_image_url: restaurant.cover_image_url ?? "",
    gallery_image_urls: toSlots(restaurant.gallery_image_urls),
    gstin: restaurant.gstin ?? "",
    legal_name: restaurant.legal_name ?? "",
    registered_address: restaurant.registered_address ?? "",
    delivery_radius_km:
      restaurant.delivery_radius_km === null
        ? ""
        : String(restaurant.delivery_radius_km),
    latitude: restaurant.latitude === null ? "" : String(restaurant.latitude),
    longitude:
      restaurant.longitude === null ? "" : String(restaurant.longitude),
    timezone: restaurant.timezone,
    whatsapp_phone: restaurant.whatsapp_phone ?? "",
    owner_phone: restaurant.owner_phone ?? "",
    support_name: restaurant.support_name ?? "",
    support_email: restaurant.support_email ?? "",
    tags: restaurant.tags ?? [],
  };
}

/** Mirrors the backend's `derive_slug`, for the live preview only. The server
 *  derives the real one — this never becomes the value that is sent. */
function previewSlug(name: string): string {
  return (
    name
      .toLowerCase()
      .replace(/[^a-z0-9]+/g, "-")
      .replace(/^-+|-+$/g, "")
      .slice(0, 48) || "restaurant"
  );
}

const field =
  "mt-1.5 w-full rounded-lg border border-black/15 bg-transparent px-3 py-2 text-sm outline-none transition focus:border-neutral-500 dark:border-white/15";
const label = "block text-sm font-medium";

/** How many pictures a kitchen may add besides its cover.
 *
 *  ⚠️ MIRRORS `MAX_GALLERY` IN `app/schemas/admin.py`, which is the one that
 *  enforces it. Rendering six boxes against a backend that accepts five is a
 *  422 the person filling the form cannot act on. */
const GALLERY_SLOTS = 5;

const emptyGallery = () => Array.from({ length: GALLERY_SLOTS }, () => "");

/** Stored URLs into fixed-length slots, so every input stays controlled. */
function toSlots(urls: string[] | null | undefined): string[] {
  const slots = emptyGallery();
  (urls ?? []).slice(0, GALLERY_SLOTS).forEach((url, i) => {
    slots[i] = url;
  });
  return slots;
}

export default function RestaurantForm({
  restaurant,
  onSubmit,
  onCancel,
  submitLabel,
}: {
  restaurant: AdminRestaurantDetail | null;
  onSubmit: (input: AdminRestaurantInput) => Promise<void>;
  onCancel: () => void;
  submitLabel: string;
}) {
  const [form, setForm] = useState<Form>(() => toForm(restaurant));
  const [problem, setProblem] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [showDetails, setShowDetails] = useState(false);

  const editing = restaurant !== null;
  const set = <K extends keyof Form>(key: K, value: Form[K]) =>
    setForm((previous) => ({ ...previous, [key]: value }));

  async function submit() {
    setProblem(null);

    if (!form.name.trim()) {
      setProblem("A name is required.");
      return;
    }

    const input: AdminRestaurantInput = { name: form.name.trim() };

    // Slug is settable once, at create. The backend ignores it on update, and
    // sending it anyway would be a lie about what the form does.
    if (!editing && form.slug.trim()) input.slug = form.slug.trim();

    for (const [key, value] of [
      ["cuisine", form.cuisine],
      ["hours", form.hours],
      ["delivery_area", form.delivery_area],
      ["whatsapp_phone", form.whatsapp_phone],
      ["owner_phone", form.owner_phone],
      ["support_name", form.support_name],
      ["support_email", form.support_email],
    ] as const) {
      const trimmed = value.trim();
      if (trimmed) (input as Record<string, unknown>)[key] = trimmed;
    }

    if (form.timezone.trim()) input.timezone = form.timezone.trim();

    // SENT EVEN WHEN EMPTY, unlike the trimmed strings above. Clearing every
    // tag is a real edit, and a field omitted on PATCH means "leave it alone"
    // — so an omitted empty list would make removing the last tag impossible.
    input.tags = form.tags;

    for (const [key, raw] of [
      ["delivery_fee_paise", form.delivery_fee],
      ["min_order_paise", form.min_order],
    ] as const) {
      if (!raw.trim()) continue;
      const paise = parseRupeesToPaise(raw);
      if (paise === null) {
        setProblem(`${key === "min_order_paise" ? "Minimum order" : "Delivery fee"} is not a valid amount.`);
        return;
      }
      input[key] = paise;
    }

    if (form.tax_rate.trim()) {
      const rate = Number(form.tax_rate);
      if (!Number.isFinite(rate) || rate < 0 || rate > 1) {
        setProblem("Tax rate is a fraction between 0 and 1 — 0.05 for 5%.");
        return;
      }
      input.tax_rate = rate;
    }

    if (form.prep_time_minutes.trim()) {
      const minutes = Number(form.prep_time_minutes);
      if (!Number.isInteger(minutes) || minutes < 0) {
        setProblem("Prep time must be a whole number of minutes.");
        return;
      }
      input.prep_time_minutes = minutes;
    }

    // Empty means "no radius", which is a real setting and not a missing one:
    // the kitchen delivers anywhere. Only a value that was typed is validated.
    // Empty means "no cover", which is NULL — sending "" would store an empty
    // string that every `card.cover_image_url ? ...` check reads as absent
    // anyway, but that only agrees by accident.
    input.cover_image_url = form.cover_image_url.trim() || null;

    // ⚠️ COMPACTED HERE, NOT AS SOMEBODY TYPES. Five inputs are rendered and a
    // kitchen with two photographs leaves three empty; dropping the blanks on
    // every keystroke would renumber the boxes under the cursor. The backend
    // drops blanks too — this is not the check, it is just not sending noise.
    input.gallery_image_urls = form.gallery_image_urls
      .map((url) => url.trim())
      .filter(Boolean);

    // ⚠️ ALL THREE OR NONE, AS FAR AS INVOICING IS CONCERNED — the backend
    // needs the GSTIN, the legal name AND the registered address before it will
    // issue a tax invoice. Sent independently anyway, because half-filled is a
    // real state while somebody is typing and refusing to save it would lose
    // the other half.
    input.gstin = form.gstin.trim().toUpperCase() || null;
    input.legal_name = form.legal_name.trim() || null;
    input.registered_address = form.registered_address.trim() || null;

    if (form.delivery_radius_km.trim()) {
      const km = Number(form.delivery_radius_km);
      if (!Number.isFinite(km) || km <= 0 || km > 100) {
        setProblem("Delivery radius is in kilometres, between 0 and 100.");
        return;
      }
      input.delivery_radius_km = km;
    } else {
      input.delivery_radius_km = null;
    }

    // Set only through the autocomplete picker (both together, or the form
    // would never produce a lone coordinate to send). Nothing to validate —
    // Google is the source of truth here, not typed digits.
    input.latitude = form.latitude ? Number(form.latitude) : null;
    input.longitude = form.longitude ? Number(form.longitude) : null;

    setBusy(true);
    try {
      await onSubmit(input);
    } catch (err) {
      setProblem(
        err instanceof ApiError ? err.message : "Could not save the restaurant.",
      );
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="max-w-2xl">
      {problem && (
        <p
          role="alert"
          className="mb-5 rounded-lg border border-red-500/30 bg-red-500/10 px-3 py-2 text-sm text-red-700 dark:text-red-300"
        >
          {problem}
        </p>
      )}

      <label className={label}>
        Restaurant name
        <input
          autoFocus
          value={form.name}
          onChange={(event) => set("name", event.target.value)}
          className={field}
          placeholder="Paradise Biryani, Secunderabad"
        />
      </label>

      {!editing && (
        <label className={`${label} mt-5`}>
          Address in links
          <input
            value={form.slug}
            onChange={(event) => set("slug", event.target.value)}
            className={`${field} font-mono`}
            placeholder={previewSlug(form.name)}
          />
          <span className="mt-1.5 block text-xs text-neutral-500">
            Leave blank for{" "}
            <span className="font-mono">{previewSlug(form.name)}</span>. This
            can&apos;t be changed later — it names the WhatsApp connection.
          </span>
        </label>
      )}

      <label className={`${label} mt-5`}>
        Owner&apos;s personal WhatsApp number
        <input
          value={form.owner_phone}
          onChange={(event) => set("owner_phone", event.target.value)}
          className={`${field} tabular-nums`}
          placeholder="919000000001"
          inputMode="numeric"
        />
        <span className="mt-1.5 block text-xs text-neutral-500">
          Digits only, with the country code and no “+”. This is where their
          sign-in code will go — the owner&apos;s own number, not the
          shop&apos;s counter phone.
        </span>
      </label>

      <label className={`${label} mt-5`}>
        Customer support contact
        <input
          value={form.support_name}
          onChange={(event) => set("support_name", event.target.value)}
          className={field}
          placeholder="Asha Reddy"
        />
        <input
          value={form.support_email}
          onChange={(event) => set("support_email", event.target.value)}
          className={`${field} mt-2`}
          placeholder="support@zaiqa.example"
          inputMode="email"
        />
        <span className="mt-1.5 block text-xs text-neutral-500">
          Who answers when a diner reports a problem. Tickets show on the
          restaurant&apos;s Customer Support page today —{" "}
          <strong>email isn&apos;t switched on yet</strong>, so the address is
          collected but nothing is sent to it. Unanswered tickets lower the
          restaurant in search after a day.
        </span>
      </label>

      <button
        type="button"
        onClick={() => setShowDetails((open) => !open)}
        className="mt-6 text-sm text-neutral-600 underline underline-offset-4 dark:text-neutral-400"
      >
        {showDetails ? "Hide" : "Show"} operating details
      </button>

      {showDetails && (
        <div className="mt-4 grid gap-5 sm:grid-cols-2">
          <label className={label}>
            Cuisine
            <input
              value={form.cuisine}
              onChange={(event) => set("cuisine", event.target.value)}
              className={field}
            />
          </label>

          {/* Beside Cuisine, because it is the same kind of claim with room
              for more than one answer — and because a rep who opens this
              disclosure to say what the kitchen cooks is the person best
              placed to say the other three things about it. */}
          <div className="sm:col-span-2">
            <ChipInput
              label="How diners might search for this kitchen"
              values={form.tags}
              onChange={(next) => set("tags", next)}
              placeholder="tiffin, then Enter"
              suggestions={TAG_SUGGESTIONS}
              max={12}
            />
            <span className="mt-1.5 block text-xs text-neutral-500">
              Words in the restaurant&apos;s own language — what it cooks, when
              it opens, who it feeds. These are matched against what a diner
              types, so &ldquo;late-night&rdquo; finds a kitchen whose cuisine
              only says &ldquo;Hyderabadi&rdquo;.
            </span>
          </div>
          <label className={label}>
            Shop&apos;s WhatsApp number
            <input
              value={form.whatsapp_phone}
              onChange={(event) => set("whatsapp_phone", event.target.value)}
              className={`${field} tabular-nums`}
              inputMode="numeric"
            />
          </label>
          <label className={label}>
            Hours
            <input
              value={form.hours}
              onChange={(event) => set("hours", event.target.value)}
              className={field}
              placeholder="11am – 11pm"
            />
          </label>
          <label className={label}>
            Delivery area
            <input
              value={form.delivery_area}
              onChange={(event) => set("delivery_area", event.target.value)}
              className={field}
            />
          </label>
          <label className={label}>
            Delivery fee
            <input
              value={form.delivery_fee}
              onChange={(event) => set("delivery_fee", event.target.value)}
              className={`${field} tabular-nums`}
              placeholder="₹39"
            />
          </label>
          <label className={label}>
            Minimum order
            <input
              value={form.min_order}
              onChange={(event) => set("min_order", event.target.value)}
              className={`${field} tabular-nums`}
              placeholder="₹200"
            />
          </label>
          <label className={label}>
            Tax rate
            <input
              value={form.tax_rate}
              onChange={(event) => set("tax_rate", event.target.value)}
              className={`${field} tabular-nums`}
              placeholder="0.05"
            />
            <span className="mt-1.5 block text-xs text-neutral-500">
              A fraction, not a percentage — 0.05 for 5%.
            </span>
          </label>
          <label className={label}>
            Prep time (minutes)
            <input
              value={form.prep_time_minutes}
              onChange={(event) => set("prep_time_minutes", event.target.value)}
              className={`${field} tabular-nums`}
              placeholder="30"
            />
          </label>
          <label className={label}>
            Delivery radius (km)
            <input
              value={form.delivery_radius_km}
              onChange={(event) => set("delivery_radius_km", event.target.value)}
              className={`${field} tabular-nums`}
              placeholder="8"
            />
            <span className="mt-1.5 block text-xs text-neutral-500">
              Orders further than this are refused before the kitchen sees
              them. Leave empty to deliver anywhere.
            </span>
          </label>
          <label className={`${label} sm:col-span-2`}>
            Location
            <PlacesAutocomplete
              onSelect={(details) => {
                set("latitude", String(details.latitude));
                set("longitude", String(details.longitude));
              }}
            />
            <span className="mt-1.5 block text-xs text-neutral-500">
              {form.latitude && form.longitude
                ? `Currently ${Number(form.latitude).toFixed(4)}, ${Number(form.longitude).toFixed(4)} — the radius above is measured from here.`
                : "Not set — the delivery radius above has nothing to measure from yet."}
            </span>
          </label>
          <label className={`${label} sm:col-span-2`}>
            Cover photo URL
            <input
              value={form.cover_image_url}
              onChange={(event) => set("cover_image_url", event.target.value)}
              className={field}
              placeholder="https://…/storefront.jpg"
            />
            <span className="mt-1.5 block text-xs text-neutral-500">
              The one picture this kitchen is shown by on NOKVO Dine. The room
              or the counter works better than a plate of food. Leave it empty
              and the card falls back to a dish photo, then to a lettered cover
              — it never looks unfinished.
            </span>
          </label>

          {/* ⚠️ A SEPARATE BLOCK FROM THE COVER, NOT SIX BOXES IN A ROW. The
              cover is what a card renders and what a diner recognises in a rail
              of twelve; these are the rest of the room. Presenting them as one
              list would invite somebody to reorder it and change which picture
              the kitchen is known by. */}
          <div className="sm:col-span-2">
            <span className={label}>More pictures</span>
            <span className="mt-1.5 mb-2 block text-xs text-neutral-500">
              Up to {GALLERY_SLOTS} more, in the order they should be shown —
              the front, the counter, the seating, the people. Optional, and
              blanks are ignored.
            </span>
            <div className="space-y-2">
              {form.gallery_image_urls.map((url, index) => (
                <input
                  key={index}
                  value={url}
                  onChange={(event) => {
                    const next = [...form.gallery_image_urls];
                    next[index] = event.target.value;
                    set("gallery_image_urls", next);
                  }}
                  className={field}
                  placeholder={`https://…/photo-${index + 1}.jpg`}
                  aria-label={`Picture ${index + 1} of ${GALLERY_SLOTS}`}
                />
              ))}
            </div>
            <span className="mt-1.5 block text-xs text-neutral-500">
              ⚠️ Collected but not shown to diners yet — there is no gallery on
              the marketplace card or the listing. Stored now so the pictures
              are there the day one exists.
            </span>
          </div>
          {/* ⚠️ THE THREE THAT DECIDE WHETHER A DINER GETS A TAX INVOICE OR A
              RECEIPT. `app/invoicing/service.py` requires all three, because
              an incomplete tax invoice is one a recipient cannot rely on —
              so the hint says so rather than letting somebody fill one field
              and assume it is done. */}
          <label className={`${label} sm:col-span-2`}>
            GSTIN
            <input
              value={form.gstin}
              onChange={(event) => set("gstin", event.target.value)}
              className={`${field} font-mono uppercase`}
              placeholder="36AAAAA0000A1Z5"
              spellCheck={false}
            />
            <span className="mt-1.5 block text-xs text-neutral-500">
              Checked against its own check digit, so a mistyped character is
              refused rather than printed on somebody&rsquo;s bill. Leave it
              empty and this kitchen&rsquo;s diners get order receipts instead
              of tax invoices.
            </span>
          </label>
          <label className={label}>
            Legal name
            <input
              value={form.legal_name}
              onChange={(event) => set("legal_name", event.target.value)}
              className={field}
              placeholder="Spice Route Foods LLP"
            />
            <span className="mt-1.5 block text-xs text-neutral-500">
              The name on the GST registration, which is often not the name
              above the door.
            </span>
          </label>
          <label className={label}>
            Registered address
            <input
              value={form.registered_address}
              onChange={(event) =>
                set("registered_address", event.target.value)
              }
              className={field}
              placeholder="12 Road No 1, Banjara Hills, Hyderabad 500034"
            />
            <span className="mt-1.5 block text-xs text-neutral-500">
              The address on the registration, not the delivery area.
            </span>
          </label>
          <label className={label}>
            Timezone
            <input
              value={form.timezone}
              onChange={(event) => set("timezone", event.target.value)}
              className={field}
            />
            <span className="mt-1.5 block text-xs text-neutral-500">
              Decides when the kitchen counts as open. Wrong here means orders
              accepted at 3am.
            </span>
          </label>
        </div>
      )}

      <div className="mt-8 flex justify-end gap-3 border-t border-black/10 pt-5 dark:border-white/10">
        <button
          onClick={onCancel}
          className="rounded-lg border border-black/15 px-4 py-2 text-sm transition hover:bg-black/5 dark:border-white/15 dark:hover:bg-white/5"
        >
          Cancel
        </button>
        <button
          onClick={submit}
          disabled={busy}
          className="rounded-lg bg-neutral-900 px-4 py-2 text-sm font-medium text-white transition hover:bg-neutral-700 disabled:opacity-50 dark:bg-white dark:text-neutral-900 dark:hover:bg-neutral-200"
        >
          {busy ? "Saving…" : submitLabel}
        </button>
      </div>
    </div>
  );
}
