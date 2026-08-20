"use client";

import { useState } from "react";

/**
 * The delivery address, as fields rather than as a sentence.
 *
 * "Please share your delivery address" produces whatever the diner happens to
 * type, and what they happen to type is missing the flat number about as often
 * as not — which is the single most common reason a rider calls. Asking for
 * the parts separately is the difference between an address and a paragraph
 * about an address.
 *
 * IT CREATES NO NEW DATA PATH, and that is deliberate. `POST /api/chat` is
 * stateless — the client sends the whole conversation each turn and nothing is
 * persisted server-side — so this form's output is submitted as an ordinary
 * message: exactly what a diner typing their address by hand already produces,
 * only complete and validated. No table, no retention policy, no consent
 * surface, because no new place for the data to live was created.
 *
 * What is true here is true of a typed address too: it travels to the model as
 * prompt content. That is not changed by this component, and it is worth
 * knowing before anything here is wired to storage.
 */

type Field = {
  name: string;
  label: string;
  autoComplete: string;
  required?: boolean;
  inputMode?: "text" | "numeric" | "tel";
  maxLength?: number;
  half?: boolean;
};

const FIELDS: Field[] = [
  {
    name: "flat",
    label: "Flat / House no.",
    autoComplete: "address-line1",
    required: true,
  },
  { name: "building", label: "Block / Apartment", autoComplete: "address-line2" },
  { name: "street", label: "Street / Area", autoComplete: "address-line3" },
  { name: "landmark", label: "Landmark", autoComplete: "off" },
  { name: "city", label: "City", autoComplete: "address-level2", required: true, half: true },
  {
    name: "pincode",
    label: "Pincode",
    autoComplete: "postal-code",
    required: true,
    inputMode: "numeric",
    maxLength: 6,
    half: true,
  },
  {
    name: "phone",
    label: "Phone",
    autoComplete: "tel",
    required: true,
    inputMode: "tel",
    maxLength: 13,
  },
];

/** Indian pincodes are six digits and never start with 0. */
const PINCODE = /^[1-9][0-9]{5}$/;
/** Indian mobiles are ten digits starting 6-9, with or without a 91 prefix. */
const PHONE = /^(?:91)?[6-9][0-9]{9}$/;

export function AddressForm({ onSubmit }: { onSubmit: (text: string) => void }) {
  const [values, setValues] = useState<Record<string, string>>({});
  const [errors, setErrors] = useState<Record<string, string>>({});

  function set(name: string, value: string) {
    setValues((current) => ({ ...current, [name]: value }));
    if (errors[name]) {
      setErrors((current) => {
        const next = { ...current };
        delete next[name];
        return next;
      });
    }
  }

  function submit() {
    const found: Record<string, string> = {};
    for (const field of FIELDS) {
      if (field.required && !(values[field.name] ?? "").trim()) {
        found[field.name] = "Required";
      }
    }
    const pincode = (values.pincode ?? "").trim();
    if (pincode && !PINCODE.test(pincode)) found.pincode = "Six digits";

    const phone = (values.phone ?? "").replace(/[^\d]/g, "");
    if (phone && !PHONE.test(phone)) found.phone = "Ten digits";

    if (Object.keys(found).length > 0) {
      setErrors(found);
      return;
    }

    onSubmit(compose(values));
  }

  return (
    <div className="mt-3 rounded-dine-card border border-dine-line bg-dine-surface p-3.5 sm:p-4">
      <p className="text-[12.5px] font-medium text-dine-ink-2">
        Delivery address
      </p>

      <div className="mt-3 grid grid-cols-2 gap-2.5">
        {FIELDS.map((field) => (
          <label
            key={field.name}
            className={field.half ? "col-span-1" : "col-span-2"}
          >
            <span className="block text-[11px] text-dine-ink-3">
              {field.label}
              {field.required && <span className="text-dine-nonveg"> *</span>}
              {errors[field.name] && (
                <span className="ml-1.5 text-dine-nonveg">
                  {errors[field.name]}
                </span>
              )}
            </span>
            <input
              value={values[field.name] ?? ""}
              onChange={(event) => set(field.name, event.target.value)}
              autoComplete={field.autoComplete}
              inputMode={field.inputMode}
              maxLength={field.maxLength}
              aria-invalid={Boolean(errors[field.name])}
              /* 16px, for the same reason the composer is: anything smaller
                 and iOS zooms the page when the field takes focus. */
              className={`mt-1 w-full rounded-[10px] border bg-dine-panel px-2.5 py-2 text-[16px] text-dine-ink outline-none transition-colors placeholder:text-dine-ink-3 focus:border-dine-brand ${
                errors[field.name] ? "border-dine-nonveg" : "border-dine-line"
              }`}
            />
          </label>
        ))}
      </div>

      <button
        type="button"
        onClick={submit}
        className="dine-focus dine-brand-gradient mt-3.5 w-full rounded-dine-pill px-4 py-2.5 text-[14px] font-medium text-dine-brand-ink shadow-[var(--dine-shadow-brand)] transition-all duration-200 hover:brightness-105 active:scale-[0.99]"
      >
        Use this address
      </button>
    </div>
  );
}

/** The fields, as the lines a rider would actually read. */
function compose(values: Record<string, string>): string {
  const clean = (name: string) => (values[name] ?? "").trim();
  const lines = [
    [clean("flat"), clean("building")].filter(Boolean).join(", "),
    clean("street"),
    clean("landmark") && `Near ${clean("landmark")}`,
    [clean("city"), clean("pincode")].filter(Boolean).join(" "),
    clean("phone") && `Phone: ${clean("phone")}`,
  ];
  return lines.filter(Boolean).join("\n");
}
