import type { AdminRestaurantInput, BusinessType } from "@/lib/api";
import { parseRupeesToPaise } from "@/lib/money";
import { EMPTY_BANK, normalizeBank, validateBank, type BankDetails } from "@/lib/bank";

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
export type Draft = BankDetails & {
  // ---------------------------------------------------------- 1. the business
  name: string;
  business_type: BusinessType;
  legal_name: string;
  registered_address: string;
  gstin: string;
  business_pan: string;
  /** Whether the owner declares annual turnover above the GST registration
   *  threshold. "" until answered — it is a question, and an unanswered one
   *  must not read as "no". */
  turnover_above_threshold: "" | "yes" | "no";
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
  /** ⚠️ CAPTURED FROM THE PLACE PICKER AND NOT SENT TO `PATCH restaurants`.
   *  These are Pidge's coverage vocabulary: its create-order refuses to book
   *  without city, state and pincode spelled out (README §54). Google already
   *  returns all three in the same `PlaceDetails` the coordinates come from, so
   *  they were being thrown away and would otherwise have to be retyped on the
   *  finish screen while the owner waits. */
  city: string;
  state: string;
  pincode: string;
  delivery_area: string;
  delivery_radius_km: string;
  // ⚠️ THERE IS DELIBERATELY NO `hours` FIELD BESIDE THESE, and re-adding one
  // is the mistake this note exists to stop. `restaurants.hours` is a
  // diner-facing SENTENCE and `toInput` builds it from the two times below —
  // a draft field would always be "" and would be shadowed at the only point
  // it could matter, so setting it would look like it worked and change
  // nothing. If a kitchen ever needs split shifts ("11–3, 7–11"), that is a
  // change to the two pickers, not a free-text box smuggled back in.
  opens_at: string;
  closes_at: string;
  timezone: string;
  prep_time_minutes: string;

  // ------------------------------------------------- 3. money and delivery
  delivery_mode: DeliveryMode;
  /** Rupees PER KILOMETRE, as typed (README §146). Converted once, at the end,
   *  by `toRestaurantInput` — the wizard never multiplies it by anything. */
  self_delivery_rate: string;
  acceptance_sla_minutes: string;
  max_concurrent_orders: string;

  // ------------------------------------------------------------- 4. contact
  owner_phone: string;
  whatsapp_phone: string;
  support_name: string;
  support_email: string;
  cover_image_url: string;
};

/**
 * Who carries the food. ONE ANSWER SINCE README §145: the restaurant's own
 * rider. NOKVO Dine has no couriers in rotation, so there is nothing to choose
 * between and the money step no longer asks — it states what happens and
 * collects the one number that follows from it.
 *
 * ⚠️ IT REMAINS A UNION OF ONE RATHER THAN BEING DELETED. The wizard persists
 * drafts to localStorage (`persist.ts`), and a rep who started an onboarding
 * before this shipped has `"pidge"` sitting in their browser. Keeping the type
 * named — and `persist.ts` validating against it — is what turns that stale
 * draft into a value that gets replaced with the default, rather than a string
 * that flows into the API and is refused there.
 *
 * ⚠️ THIS WAS BRIEFLY A THREE-WAY, AND THE MIDDLE OPTION IS GONE ON PURPOSE.
 * "A courier, with the restaurant absorbing the difference" is
 * `flat_delivery_fee` — a real column with real semantics (README §51), and a
 * subsidy nobody should be signed up to while a rep is standing over them at
 * onboarding. With no courier to absorb a difference FROM, it is now inert on
 * every path; the column and its PATCH survive untouched for the day couriers
 * come back.
 */
export type DeliveryMode = "in_house";

export const EMPTY_DRAFT: Draft = {
  ...EMPTY_BANK,
  name: "",
  business_type: "company",
  legal_name: "",
  registered_address: "",
  gstin: "",
  business_pan: "",
  turnover_above_threshold: "",
  cuisine: "",
  tags: [],
  latitude: "",
  longitude: "",
  location_label: "",
  city: "",
  state: "",
  pincode: "",
  delivery_area: "",
  delivery_radius_km: "",
  opens_at: "",
  closes_at: "",
  timezone: "Asia/Kolkata",
  prep_time_minutes: "",
  delivery_mode: "in_house",
  self_delivery_rate: "",
  acceptance_sla_minutes: "",
  max_concurrent_orders: "",
  owner_phone: "",
  whatsapp_phone: "",
  support_name: "",
  support_email: "",
  cover_image_url: "",
};

/** ₹10 per kilometre, the cap the API enforces on a restaurant's own rider
 *  rate (README §146). Mirrored here only to say so before the request is
 *  sent; the server decides.
 *
 *  ⚠️ IT REPLACED A ₹30 CAP ON A FLAT FEE, AND BOUNDS SOMETHING ELSE. ₹30 was
 *  the most a diner could pay for a delivery; this caps each kilometre, and
 *  `delivery_radius_km` — asked two steps earlier — is what bounds the bill. */
export const SELF_DELIVERY_PER_KM_CAP_RUPEES = 10;

/** Mirrors the backend's `derive_slug`, for the live preview only. The server
 *  derives the real one — this never becomes the value that is sent. */
// ⚠️ AND NO `slug` ON THE DRAFT EITHER. The server derives the real one from
// the name; a draft field was there, was never read by anything, and looked
// like something a rep could set. This preview is for display only.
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
  { id: "business", title: "Restaurant and owner", short: "Owner" },
  { id: "place", title: "Operations", short: "Ops" },
  { id: "money", title: "Delivery and settlements", short: "Money" },
  { id: "plan", title: "Plan", short: "Plan" },
  { id: "documents", title: "Documents", short: "Documents" },
  // ⚠️ PAY SITS BEFORE CONNECT, AND THE ORDER IS THE §124 DECISION. Payment is
  // a hard gate: nothing trades until the first ₹7,500 has been collected, and
  // Meta's single-use code must not be spent on a restaurant that cannot then
  // be opened. This is also the step where the restaurant stops being a draft —
  // it is created server-side on entry, because a payment needs something to
  // be paid for.
  { id: "pay", title: "Payment", short: "Pay" },
  { id: "connect", title: "Connect WhatsApp", short: "Connect" },
] as const;

export type StepId = (typeof STEPS)[number]["id"];

/**
 * Steps a trial never visits.
 *
 * ⚠️ **`"pay"` IS NOT IN HERE, AND MUST NOT BE ADDED.** It is tempting — a
 * trial collects nothing — but that step is also where the restaurant STOPS
 * BEING A DRAFT and is created server-side. Dropping it leaves a trial
 * onboarding with nothing that ever writes a row: the rep walks from the
 * documents straight to Meta's popup and connects a WhatsApp number to a
 * restaurant that does not exist. It is renamed on a trial, not removed — see
 * `stepsFor`.
 */
const SKIPPED_ON_TRIAL: readonly StepId[] = ["plan"];

export type Step = { id: StepId; title: string; short: string };

/**
 * The steps this onboarding actually has, which depends on the trial (§215).
 *
 * ⚠️ **PLAN AND PAY ARE ABSENT ON A TRIAL, NOT DISABLED.** A trial is sold with
 * no plan and no price — `RestaurantCreateIn` refuses both — and nothing is
 * charged, so both screens would be screens a rep clicks through to do nothing.
 * Removing them from the rail is also what keeps `Stepper`'s promise honest:
 * its whole argument is that the rail answers "how many more of these are
 * there?", and a rail that counts two steps nobody fills is a worse answer than
 * no rail.
 *
 * ⚠️ AND THE PAY STEP IS RENAMED RATHER THAN REPLACED. It is still the step
 * where the restaurant stops being a draft and is created server-side — the
 * §124 shape is unchanged. What is gone on a trial is only the money, so it is
 * called what it now does.
 */
export function stepsFor(trial: boolean): Step[] {
  return STEPS.filter(
    (step) => !trial || !SKIPPED_ON_TRIAL.includes(step.id),
  ).map((step) =>
    // ⚠️ THE SAME STEP ID EITHER WAY (`"pay"`), DELIBERATELY. The page branches
    // on the id and `PayStep` creates the restaurant on both paths; two ids
    // would mean two code paths through the one call that writes a row — the
    // call that must not run twice.
    trial && step.id === "pay"
      ? { id: step.id, title: "Create the restaurant", short: "Create" }
      : { ...step },
  );
}

// ---------------------------------------------------------------- validation
//
// ⚠️ VALIDATED PER STEP, AND ONLY ON WHAT WAS TYPED. A rep can walk past any
// of the first steps leaving boxes empty — the only field that blocks is the name,
// because a restaurant needs one. What is refused is a value that was ENTERED
// and is wrong, caught on the step where it was typed rather than four screens
// later when the mistake is no longer on screen.

function rupees(raw: string, what: string): string | null {
  if (!raw.trim()) return null;
  return parseRupeesToPaise(raw) === null ? `${what} is not a valid amount.` : null;
}

function limit(value: string, max: number): string {
  return value.length <= max ? value : `${value.slice(0, max - 3)}...`;
}

export function validateStep(step: StepId, draft: Draft): string | null {
  if (step === "business") {
    if (!draft.name.trim()) return "The restaurant needs a name.";

    // ⚠️ THE SERVER IS THE RULE; THIS IS WHERE SOMEBODY MEETS IT.
    // `RestaurantCreate._tax_identity_is_complete` refuses the same three
    // things, and must, because the staff restaurant page posts to the same
    // route. Repeating them here is what turns a 422 at the end of a visit
    // into a sentence on the step that asks.
    if (!draft.business_pan.trim()) {
      return "A business PAN is required — it is what the settlement account is registered against.";
    }
    if (!draft.turnover_above_threshold) {
      return "Say whether annual turnover is above the GST threshold. It decides whether a GSTIN is required.";
    }
    if (draft.turnover_above_threshold === "yes" && !draft.gstin.trim()) {
      return "Turnover above the GST threshold requires a GSTIN.";
    }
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
    // ⚠️ **REQUIRED SINCE §208, AND IT IS THE ONLY DOOR THE OWNER HAS.** They
    // sign in with a code sent to this number over WhatsApp — `AuthForm` offers
    // nothing else, because §42 established there is no identity-only Facebook
    // login to build. A rep who tabbed past this box created a restaurant whose
    // owner could never reach their own console, and the finish screen said
    // "they can sign in" regardless: `owner.can_sign_in` describes the Facebook
    // identity the signup proved, which is a different fact.
    //
    // `RestaurantCreate` refuses it too — this is where somebody meets it.
    const owner = draft.owner_phone.trim();
    if (!owner) {
      return "The owner's WhatsApp number is required — it is the only way they can sign in.";
    }
    if (!/^\d+$/.test(owner)) {
      return "The owner's number must be digits only, with no “+” or spaces.";
    }
    if (owner.length < 8 || owner.length > 15) {
      return "The owner's number must be between 8 and 15 digits.";
    }
    const email = draft.support_email.trim();
    if (email && !/^[^@\s]+@[^@\s]+\.[^@\s]+$/.test(email)) {
      return "That support address does not look like an email address.";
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
    const bankProblem = validateBank(draft);
    if (bankProblem) return bankProblem;
    // ⚠️ NO LONGER CONDITIONAL ON THE MODE — README §145 left one mode, so the
    // rate is always needed. It used to sit behind `delivery_mode === "in_house"`
    // because a courier-delivered restaurant had no fee to set.
    //
    // ⚠️ AND IT IS NOW THE ONLY PLACE ANYBODY IS MADE TO ANSWER. README §146
    // deleted the server-side seed: an omitted rate reaches the API as NULL,
    // is accepted, and the restaurant then delivers free of charge without
    // anybody having decided that. The API cannot tell "they chose 0" from
    // "nobody asked"; this step can, because there is a person in front of it.
    //
    // ⚠️ REQUIRED, BECAUSE NULL IS "NEVER CONFIGURED" AND 0 IS A REAL CHOICE.
    // `Restaurant.self_delivery_per_km_paise` is nullable precisely so that a
    // restaurant which picked free delivery is not re-asked forever — which
    // means the wizard has to make somebody actually answer once.
    const problem = rupees(draft.self_delivery_rate, "The rider rate");
    if (problem) return problem;

    if (!draft.self_delivery_rate.trim()) {
      return "Set what this restaurant charges per kilometre for its own rider — 0 for free delivery.";
    }
    const paise = parseRupeesToPaise(draft.self_delivery_rate);
    if (paise !== null && paise > SELF_DELIVERY_PER_KM_CAP_RUPEES * 100) {
      return `A restaurant's own rider rate is capped at ₹${SELF_DELIVERY_PER_KM_CAP_RUPEES} per km.`;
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

  const text = (value: string) => value.trim() || null;
  const generatedHours =
    draft.opens_at && draft.closes_at
      ? `${draft.opens_at}–${draft.closes_at}`
      : null;
  const generatedDeliveryArea =
    draft.delivery_radius_km.trim() && draft.location_label.trim()
      ? limit(
          `Within ${draft.delivery_radius_km.trim()} km of ${draft.location_label.trim()}`,
          200,
        )
      : null;

  input.cuisine = text(draft.cuisine);
  input.legal_name = text(draft.legal_name);
  input.registered_address = text(draft.registered_address);
  input.gstin = draft.gstin.trim().toUpperCase() || null;
  input.business_pan = draft.business_pan.trim().toUpperCase() || null;
  input.turnover_above_threshold =
    draft.turnover_above_threshold === ""
      ? null
      : draft.turnover_above_threshold === "yes";
  input.delivery_area = generatedDeliveryArea;
  input.hours = generatedHours;
  input.support_name = text(draft.support_name);
  input.support_email = text(draft.support_email);
  input.owner_phone = text(draft.owner_phone);
  if (draft.bank_account_number.trim()) Object.assign(input, normalizeBank(draft));

  if (draft.timezone.trim()) input.timezone = draft.timezone.trim();

  // Both or neither — `validateStep` has already refused one alone.
  input.opens_at = draft.opens_at || null;
  input.closes_at = draft.closes_at || null;

  input.latitude = draft.latitude ? Number(draft.latitude) : null;
  input.longitude = draft.longitude ? Number(draft.longitude) : null;
  input.delivery_radius_km = draft.delivery_radius_km
    ? Number(draft.delivery_radius_km)
    : null;

  // ⚠️ NEITHER `tax_rate` NOR `min_order_paise` IS SENT ANY MORE, AND THE TWO
  // ABSENCES MEAN DIFFERENT THINGS.
  //
  // `tax_rate` is not sent because it is no longer a choice: restaurant supply
  // is 5% GST, and `Restaurant.tax_rate` now DEFAULTS to `GST_RATE` so an
  // omitted field lands on 5% rather than on 0. Sending a literal from here
  // would be a second definition of a number that ends up on a tax invoice.
  //
  // `min_order_paise` is not sent because the question was dropped, and its
  // column default of 0 already means "no minimum" — which is the right answer
  // for a kitchen nobody asked. Both stay settable by PATCH.
  if (draft.prep_time_minutes.trim()) {
    input.prep_time_minutes = Number(draft.prep_time_minutes);
  }

  // ⚠️ STILL SENT, THOUGH IT IS NOW THE ONLY VALUE AND THE COLUMN DEFAULTS TO
  // IT. The row should say what was agreed rather than what the column
  // happened to default to.
  input.self_delivery = true;
  // Paise per kilometre (README §146). The `?? 0` cannot fire: `validate`
  // refuses this step while the field is blank or unparseable, and it is left
  // in because a fallback that reads as "free delivery" is the safe direction
  // for a value this one cannot be trusted to have.
  input.self_delivery_per_km_paise =
    parseRupeesToPaise(draft.self_delivery_rate) ?? 0;
  // `flat_delivery_fee` is deliberately NOT sent: onboarding no longer offers
  // the subsidy, and the column already defaults to false. See `DeliveryMode`.

  return input;
}
