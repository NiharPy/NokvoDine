import type { AdminRestaurantInput } from "@/lib/api";
import { parseRupeesToPaise } from "@/lib/money";

/**
 * Everything the rep types, in one flat object, across every step.
 *
 * ⚠️ ONE DRAFT AND NOT ONE PER STEP. The steps are a way of ASKING, not a way
 * of storing: `POST /restaurants/onboard` still takes a single restaurant body,
 * so a per-step shape would have to be reassembled at the end and would let the
 * two drift. Splitting the form must not split the thing the form is building.
 *
 * ⚠️ EVERY NUMBER IS HELD AS A STRING, with `""` meaning unknown — the rule
 * `RestaurantForm` and `MenuItemDialog` already follow. Held as numbers, a
 * half-typed "4" becomes 4 and a cleared box becomes 0; and 0 is a real
 * delivery fee, so the form would make a claim nobody made.
 */
export type Draft = {
  // ---------------------------------------------------------- 1. the business
  name: string;
  slug: string;
  legal_name: string;
  registered_address: string;
  gstin: string;
  business_pan: string;
  cuisine: string;
  tags: string[];

  // ------------------------------------------------------- 2. where and when
  latitude: string;
  longitude: string;
  /** What Google called the place the coordinates came from. DISPLAY ONLY —
   *  never sent, and not `registered_address`, which is the address on the GST
   *  registration and is frequently a different building. It exists so the rep
   *  can see WHICH place they picked; two coordinates to four decimals are not
   *  something anybody can check by looking. */
  location_label: string;
  delivery_area: string;
  delivery_radius_km: string;
  opens_at: string;
  closes_at: string;
  hours: string;
  timezone: string;
  prep_time_minutes: string;

  // ------------------------------------------------- 3. money and delivery
  delivery_mode: DeliveryMode;
  delivery_fee: string;
  self_delivery_fee: string;
  min_order: string;
  tax_rate: string;
  acceptance_sla_minutes: string;
  max_concurrent_orders: string;

  // ---------------------------------------------------------- 4. the people
  owner_phone: string;
  whatsapp_phone: string;
  support_name: string;
  support_email: string;
  cover_image_url: string;
};

/**
 * How this kitchen's delivery is paid for.
 *
 * ⚠️ ONE QUESTION, NOT TWO SWITCHES, and that is the point of the union.
 * `self_delivery` and `flat_delivery_fee` are separate booleans on the model
 * with genuinely different meanings — one turns the courier router OFF, the
 * other leaves it on and has the restaurant absorb the difference — and a form
 * offering them as two independent toggles invites the fourth combination,
 * "own rider AND flat fee", which means nothing. Three named answers cannot
 * express the nonsense state.
 */
export type DeliveryMode = "courier_actual" | "courier_flat" | "own_rider";

export const EMPTY_DRAFT: Draft = {
  name: "",
  slug: "",
  legal_name: "",
  registered_address: "",
  gstin: "",
  business_pan: "",
  cuisine: "",
  tags: [],
  latitude: "",
  longitude: "",
  location_label: "",
  delivery_area: "",
  delivery_radius_km: "",
  opens_at: "",
  closes_at: "",
  hours: "",
  timezone: "Asia/Kolkata",
  prep_time_minutes: "",
  delivery_mode: "courier_actual",
  delivery_fee: "",
  self_delivery_fee: "",
  min_order: "",
  tax_rate: "",
  acceptance_sla_minutes: "",
  max_concurrent_orders: "",
  owner_phone: "",
  whatsapp_phone: "",
  support_name: "",
  support_email: "",
  cover_image_url: "",
};

/** ₹30, the cap the API enforces on a restaurant's own rider fee. Mirrored
 *  here only to say so before the request is sent; the server decides. */
export const SELF_DELIVERY_FEE_CAP_RUPEES = 30;

/** Mirrors the backend's `derive_slug`, for the live preview only. The server
 *  derives the real one — this never becomes the value that is sent. */
export function previewSlug(name: string): string {
  return (
    name
      .toLowerCase()
      .replace(/[^a-z0-9]+/g, "-")
      .replace(/^-+|-+$/g, "")
      .slice(0, 48) || "restaurant"
  );
}

// --------------------------------------------------------------------- steps

export const STEPS = [
  { id: "business", title: "The business", short: "Business" },
  { id: "place", title: "Where and when", short: "Place" },
  { id: "money", title: "Money and delivery", short: "Money" },
  { id: "people", title: "People", short: "People" },
  { id: "plan", title: "Plan", short: "Plan" },
  { id: "documents", title: "Documents", short: "Documents" },
  { id: "connect", title: "Connect WhatsApp", short: "Connect" },
] as const;

export type StepId = (typeof STEPS)[number]["id"];

// ---------------------------------------------------------------- validation
//
// ⚠️ VALIDATED PER STEP, AND ONLY ON WHAT WAS TYPED. A rep can walk past any
// of steps 1-4 leaving boxes empty — the only field that blocks is the name,
// because a restaurant needs one. What is refused is a value that was ENTERED
// and is wrong, caught on the step where it was typed rather than four screens
// later when the mistake is no longer on screen.

function rupees(raw: string, what: string): string | null {
  if (!raw.trim()) return null;
  return parseRupeesToPaise(raw) === null ? `${what} is not a valid amount.` : null;
}

export function validateStep(step: StepId, draft: Draft): string | null {
  if (step === "business") {
    if (!draft.name.trim()) return "The restaurant needs a name.";
    // Shape only, so the message arrives while the card is still in the rep's
    // hand. The API re-checks it, and also cross-checks it against the GSTIN —
    // a check this cannot do because it needs both numbers to be valid first.
    const pan = draft.business_pan.trim().toUpperCase();
    if (pan && !/^[A-Z]{5}[0-9]{4}[A-Z]$/.test(pan)) {
      return "A PAN is five letters, four digits, then one letter — like AAACA0000A.";
    }
    const gstin = draft.gstin.trim().toUpperCase();
    if (gstin && gstin.length !== 15) {
      return "A GSTIN is 15 characters.";
    }
    // The cheap half of the server's cross-check, done here so a mistyped
    // character is caught on this screen rather than at the very last step.
    if (pan && gstin.length === 15 && gstin.slice(2, 12) !== pan) {
      return "The PAN and the GSTIN disagree — a GSTIN's middle ten characters are the PAN. One of them is mistyped.";
    }
    return null;
  }

  if (step === "place") {
    if (draft.delivery_radius_km.trim()) {
      const km = Number(draft.delivery_radius_km);
      if (!Number.isFinite(km) || km <= 0 || km > 100) {
        return "Delivery radius is in kilometres, between 0 and 100.";
      }
      if (!draft.latitude || !draft.longitude) {
        // ⚠️ A RADIUS WITH NO CENTRE IS NOT A LOOSER SETTING, IT IS AN INERT
        // ONE. `app/chat/address.py:too_far` skips the check when either side
        // has no coordinates, so this saves as though it were configured and
        // then silently never refuses anything.
        return "Pick the restaurant's location — a delivery radius has nothing to measure from without it.";
      }
    }
    // Either both times or neither. One alone cannot answer "is it open?", and
    // storing half of it looks configured while behaving as though it is not.
    if (Boolean(draft.opens_at) !== Boolean(draft.closes_at)) {
      return "Set both opening and closing time, or leave both empty.";
    }
    if (draft.prep_time_minutes.trim()) {
      const minutes = Number(draft.prep_time_minutes);
      if (!Number.isInteger(minutes) || minutes < 0 || minutes > 600) {
        return "Prep time is a whole number of minutes, up to 600.";
      }
    }
    return null;
  }

  if (step === "money") {
    const bad =
      rupees(draft.delivery_fee, "The delivery fee") ??
      rupees(draft.min_order, "The minimum order");
    if (bad) return bad;

    if (draft.tax_rate.trim()) {
      const rate = Number(draft.tax_rate);
      if (!Number.isFinite(rate) || rate < 0 || rate > 1) {
        return "Tax rate is a fraction between 0 and 1 — 0.05 for 5%.";
      }
    }

    if (draft.delivery_mode === "own_rider") {
      // ⚠️ REQUIRED HERE, BECAUSE NULL IS "NEVER CONFIGURED" AND 0 IS A REAL
      // CHOICE. `Restaurant.self_delivery_fee_paise` is nullable precisely so
      // that a restaurant which picked free delivery is not re-asked forever —
      // which means the wizard has to make somebody actually answer once.
      const problem = rupees(draft.self_delivery_fee, "The rider fee");
      if (problem) return problem;
      if (!draft.self_delivery_fee.trim()) {
        return "Set what this restaurant charges for its own rider — 0 for free delivery.";
      }
      const paise = parseRupeesToPaise(draft.self_delivery_fee);
      if (paise !== null && paise > SELF_DELIVERY_FEE_CAP_RUPEES * 100) {
        return `A restaurant's own rider fee is capped at ₹${SELF_DELIVERY_FEE_CAP_RUPEES}.`;
      }
    }

    if (draft.acceptance_sla_minutes.trim()) {
      const minutes = Number(draft.acceptance_sla_minutes);
      if (!Number.isInteger(minutes) || minutes < 1 || minutes > 240) {
        return "Time to accept is a whole number of minutes, between 1 and 240.";
      }
    }
    if (draft.max_concurrent_orders.trim()) {
      const most = Number(draft.max_concurrent_orders);
      if (!Number.isInteger(most) || most < 0) {
        return "Orders at once is a whole number — 0 for no limit.";
      }
    }
    return null;
  }

  if (step === "people") {
    for (const [value, what] of [
      [draft.owner_phone, "The owner's number"],
      [draft.whatsapp_phone, "The shop's number"],
    ] as const) {
      const digits = value.trim();
      if (!digits) continue;
      if (!/^\d+$/.test(digits)) {
        return `${what} must be digits only, with no “+” or spaces.`;
      }
      if (digits.length < 8 || digits.length > 15) {
        return `${what} must be between 8 and 15 digits.`;
      }
    }
    const email = draft.support_email.trim();
    if (email && !/^[^@\s]+@[^@\s]+\.[^@\s]+$/.test(email)) {
      return "That support address does not look like an email address.";
    }
    return null;
  }

  return null;
}

// ------------------------------------------------------------------- the body

/**
 * The draft, as the API's restaurant body.
 *
 * ⚠️ ONE CONVERSION, AT THE END, AND NOTHING PARTIAL IS EVER POSTED. Nothing is
 * saved until Meta returns a code — see the page — so this runs once, on the
 * last step. Every step's `validateStep` has already passed by then, so the
 * parsing here is total rather than defensive.
 *
 * `accepts_orders` is deliberately NOT sent. `POST /restaurants/onboard` forces
 * it false: the kitchen stays shut until the OWNER accepts the terms on their
 * OWN phone, and a value sent from here would be silently overwritten — which
 * is worse than not offering it.
 */
export function draftToInput(
  draft: Draft,
): AdminRestaurantInput & { name: string } {
  // The name is narrowed to non-optional because `onboardRestaurant` requires
  // it — and `validateStep("business", ...)` has already refused an empty one,
  // so this is a fact rather than an assertion.
  const input: AdminRestaurantInput & { name: string } = {
    name: draft.name.trim(),
  };

  if (draft.slug.trim()) input.slug = draft.slug.trim();

  const text = (value: string) => value.trim() || null;

  input.cuisine = text(draft.cuisine);
  input.legal_name = text(draft.legal_name);
  input.registered_address = text(draft.registered_address);
  input.gstin = draft.gstin.trim().toUpperCase() || null;
  input.business_pan = draft.business_pan.trim().toUpperCase() || null;
  input.delivery_area = text(draft.delivery_area);
  input.hours = text(draft.hours);
  input.cover_image_url = text(draft.cover_image_url);
  input.support_name = text(draft.support_name);
  input.support_email = text(draft.support_email);
  input.owner_phone = text(draft.owner_phone);
  input.whatsapp_phone = text(draft.whatsapp_phone);
  input.tags = draft.tags;

  if (draft.timezone.trim()) input.timezone = draft.timezone.trim();

  // Both or neither — `validateStep` has already refused one alone.
  input.opens_at = draft.opens_at || null;
  input.closes_at = draft.closes_at || null;

  input.latitude = draft.latitude ? Number(draft.latitude) : null;
  input.longitude = draft.longitude ? Number(draft.longitude) : null;
  input.delivery_radius_km = draft.delivery_radius_km
    ? Number(draft.delivery_radius_km)
    : null;

  const fee = parseRupeesToPaise(draft.delivery_fee);
  if (fee !== null) input.delivery_fee_paise = fee;
  const min = parseRupeesToPaise(draft.min_order);
  if (min !== null) input.min_order_paise = min;

  if (draft.tax_rate.trim()) input.tax_rate = Number(draft.tax_rate);
  if (draft.prep_time_minutes.trim()) {
    input.prep_time_minutes = Number(draft.prep_time_minutes);
  }
  if (draft.acceptance_sla_minutes.trim()) {
    input.acceptance_sla_minutes = Number(draft.acceptance_sla_minutes);
  }
  if (draft.max_concurrent_orders.trim()) {
    input.max_concurrent_orders = Number(draft.max_concurrent_orders);
  }

  // ⚠️ ALWAYS SENT, ALL THREE, INCLUDING THE FALSE ONES. These are booleans
  // with real defaults on the model, so omitting them is indistinguishable
  // from choosing the default — and the rep DID choose, on the money step.
  // Sending the choice makes the row say what was agreed rather than what the
  // column happened to default to.
  input.self_delivery = draft.delivery_mode === "own_rider";
  input.flat_delivery_fee = draft.delivery_mode === "courier_flat";
  if (draft.delivery_mode === "own_rider") {
    input.self_delivery_fee_paise =
      parseRupeesToPaise(draft.self_delivery_fee) ?? 0;
  }

  return input;
}
