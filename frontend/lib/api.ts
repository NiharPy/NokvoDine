/**
 * Client for the FastAPI backend.
 *
 * Every call sends `credentials: "include"` because the session lives in an
 * httpOnly cookie the browser will not attach on a cross-origin request
 * otherwise. The backend must allow this exact origin — see `cors_origins`
 * in backend/app/core/config.py.
 */

const API_URL = process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000";

export type Role = "owner" | "superadmin" | "ultraadmin";

/**
 * Whether this role reaches the staff console at all.
 *
 * ⚠️ ONE PREDICATE, NOT A COMPARISON REPEATED IN FOUR PLACES. `ultraadmin` sits
 * ABOVE `superadmin`, so every `role === "superadmin"` written before it existed
 * silently excluded the higher tier — the console, the account panel and the
 * post-login redirect each had their own copy of that comparison, and each would
 * have had to be found and fixed independently. Mirrors `User.is_superadmin` on
 * the backend, which answers the same question and is the one that enforces it.
 */
export function isStaff(role: Role): boolean {
  return role === "superadmin" || role === "ultraadmin";
}

/** The narrow tier: deciding who operates the platform. */
export function isUltraAdmin(role: Role): boolean {
  return role === "ultraadmin";
}

export type User = {
  id: number;
  name: string;
  restaurant_id: number | null;
  /** Decides which console to render. It never decides what is allowed —
   *  FastAPI authorises every request regardless. */
  role: Role;
  /** Which proofs of identity this account has. The Facebook id and the
   *  Google subject are never sent — there is no reason to publish an
   *  account key. */
  facebook_linked: boolean;
  /** README §74/§76. Whether this account has signed in with Google at least
   *  once. Staff-only; always false for a restaurant account. */
  google_bound: boolean;
  created_at: string;
  /** What this restaurant's plan unlocks.
   *
   *  ⚠️ COMPUTED SERVER-SIDE, NEVER DERIVED FROM `PLANS` BELOW. That table is
   *  for the pricing cards and has already drifted — its `Plan` type has no
   *  `marketing` field — so it cannot answer this and would answer a related
   *  question wrongly if somebody added one by hand.
   *
   *  ⚠️ AND IT DECIDES WHAT IS DRAWN, NEVER WHAT IS ALLOWED. The API refuses
   *  independently; hiding a tab tidies a toolbar and protects nothing. */
  features: Partial<Record<"marketing" | "analytics" | "priority", boolean>>;
};

// All *_paise fields are integer paise. Format with lib/money.ts at the point
// of display only — never round-trip a formatted string back into a number.

/** One answer a diner may choose, and what choosing it costs.
 *  `price_delta_paise` is signed — "small, −₹30" is a real menu line. */
export type MenuOption = {
  id: number;
  name: string;
  price_delta_paise: number;
  available: boolean;
  is_default: boolean;
  sort_order: number;
};

/** One question asked about a dish. `min_select >= 1` IS "required" — there is
 *  no separate flag, here or in the database, because two fields that must
 *  agree drift apart. */
export type MenuOptionGroup = {
  id: number;
  title: string;
  min_select: number;
  max_select: number;
  sort_order: number;
  options: MenuOption[];
};

export type MenuOptionInput = {
  id?: number | null;
  name: string;
  price_delta_paise?: number;
  available?: boolean;
  is_default?: boolean;
};

export type MenuOptionGroupInput = {
  id?: number | null;
  title: string;
  min_select?: number;
  max_select?: number;
  options: MenuOptionInput[];
};

export type MenuItem = {
  id: number;
  category_id: number;
  name: string;
  price_paise: number;
  description: string | null;
  veg: boolean;
  spice: string | null;
  popular: boolean;
  available: boolean;
  customizable: string[];
  option_groups: MenuOptionGroup[];
  sort_order: number;

  image_url: string | null;
  // Macros are strings, not numbers: Postgres NUMERIC serialises as a decimal
  // string, and parsing it to a float here would reintroduce the rounding this
  // deliberately avoids. Null means "not known", never zero.
  calories: number | null;
  protein_g: string | null;
  carbs_g: string | null;
  fat_g: string | null;
  ingredients: string[];
  tags: string[];

  /** How many servings are left, or `null` when this kitchen does not count
   *  this dish. **Null is not zero** — null is unlimited and renders no badge,
   *  0 means "prepped some, they are gone" and the dish is switched off. */
  portions_remaining: number | null;
  /** What the last prep was set to, for "12 of 40 left". A top-up deliberately
   *  does not move it, so it is a record of the prep rather than a running
   *  total. */
  portions_initial: number | null;
  /** When the portion counter switched this dish off. `null` on a dish an owner
   *  pulled by hand — which is how the console knows a "sold out" badge from an
   *  "unavailable" one. */
  sold_out_at: string | null;
};

export type MenuCategory = {
  id: number;
  slug: string;
  title: string;
  sort_order: number;
  items: MenuItem[];
};

export type OrderStatus =
  | "new"
  | "preparing"
  /** The food exists and is waiting for somebody to carry it. What the KITCHEN
   *  taps; `out_for_delivery` is what the RIDER taps when they actually leave.
   *  A kitchen that never uses it moves straight past — forward skips are legal
   *  on both sides. */
  | "ready"
  | "out_for_delivery"
  | "completed"
  | "cancelled";

/**
 * The forward path an order walks, mirroring `LIFECYCLE` in
 * `backend/app/models/order.py`. `cancelled` is deliberately absent: it is an
 * exit, not a stage, so "advance this order" can never suggest cancelling it.
 *
 * The board drives its single advance button from `nextStatus` below, which is
 * why the UI can no longer offer a transition the service refuses. The old
 * two-state toggle had a "Reopen" button sending `completed -> new`, and
 * `OrderService._ALLOWED` has always rejected that — the button could only ever
 * have failed.
 */
export const ORDER_LIFECYCLE: readonly OrderStatus[] = [
  "new",
  "preparing",
  "ready",
  "out_for_delivery",
  "completed",
] as const;

/**
 * The stages the live board draws a column for: the lifecycle minus its end.
 *
 * ⚠️ **DERIVED, NEVER RETYPED.** `completed` left the board in §171 and moved
 * to `/orders/completed`, and a hand-written list here would be a second
 * lifecycle to keep in step with `backend/app/models/order.py` — the exact
 * drift `ORDER_LIFECYCLE`'s own docstring exists to prevent. Adding a stage
 * server-side adds a column; it does not also need editing here.
 */
export const BOARD_STAGES: readonly OrderStatus[] = ORDER_LIFECYCLE.filter(
  (status) => status !== "completed",
);

/**
 * Nothing leaves these. `OrderService._ALLOWED[completed]` and
 * `[cancelled]` are both the empty set — "Nothing leaves a terminal state."
 *
 * They are what `/orders/completed` shows, and the reason it shows no buttons:
 * there is no transition left to offer. `api/orders.py`'s own header records a
 * "Reopen" button that sent `completed -> new` and could only ever have failed.
 */
export const TERMINAL_STATUSES: readonly OrderStatus[] = [
  "completed",
  "cancelled",
] as const;

export const isTerminal = (status: OrderStatus): boolean =>
  TERMINAL_STATUSES.includes(status);

/** What the restaurant reads on the board. */
export const ORDER_STATUS_LABELS: Record<OrderStatus, string> = {
  new: "New",
  preparing: "In the kitchen",
  ready: "Ready",
  out_for_delivery: "Out for delivery",
  completed: "Delivered",
  cancelled: "Cancelled",
};

/**
 * The two that are wrong for an order nobody delivered.
 *
 * ⚠️ **"Delivered" ON A COLLECTION IS THE EXACT MISTAKE §169 WROTE A SECOND MAP
 * TO AVOID** — `TAKEAWAY_STATUS_LABELS` in `app/models/order.py` says it of the
 * diner's wording: `completed` reading "delivered" is "wording that is nearly
 * correct… the kind a reviewer skims past". The console said it too, and the
 * completed tab is where it became visible: a row marked *Collected* in one
 * column and *Delivered* in the next.
 *
 * Only the keys that DIFFER are listed. That is not a substitution — the other
 * four are the same word for both modes, and writing them out twice would be
 * two places to edit "In the kitchen".
 */
export const TAKEAWAY_STATUS_LABELS: Partial<Record<OrderStatus, string>> = {
  ready: "Ready to collect",
  completed: "Collected",
};

/** And for a diner sitting in the dining room (§190).
 *
 *  ⚠️ `ready` IS WHERE THE THREE MODES GENUINELY DIVERGE. Telling a waiter an
 *  order is "ready to collect" when the diner is sitting at table 7 points the
 *  wrong person at the pass. */
export const DINE_IN_STATUS_LABELS: Partial<Record<OrderStatus, string>> = {
  ready: "Take to table",
  completed: "Served",
};

/** The label for one order, in its own mode. */
export const statusLabel = (
  status: OrderStatus,
  mode: FulfilmentMode = "delivery",
): string =>
  (mode === "takeaway"
    ? TAKEAWAY_STATUS_LABELS[status]
    : mode === "dine_in"
      ? DINE_IN_STATUS_LABELS[status]
      : undefined) ?? ORDER_STATUS_LABELS[status];

/** How the food reaches the diner. Mirrors `app/models/order.py`. */
export type FulfilmentMode = "delivery" | "takeaway" | "dine_in";

/** The wording on the button that moves an order one step forward. */
export const ORDER_ADVANCE_LABELS: Partial<Record<OrderStatus, string>> = {
  new: "Start cooking",
  preparing: "Food ready",
  ready: "Send out",
  out_for_delivery: "Mark delivered",
};

/** The same button on an order the diner is collecting.
 *
 *  ⚠️ `ready` IS THE LAST STEP, NOT THE MIDDLE ONE. "Send out" is a rider
 *  instruction and there is no rider; the counter hands the bag over and the
 *  order is done. `out_for_delivery` is unreachable — see `nextStatus` below. */
export const TAKEAWAY_ADVANCE_LABELS: Partial<Record<OrderStatus, string>> = {
  new: "Start cooking",
  preparing: "Food ready",
  ready: "Collected",
};

/** And on a round for a table. Same shape as a collection — `ready` is the
 *  last step, because the next thing that happens is a waiter carrying it. */
export const DINE_IN_ADVANCE_LABELS: Partial<Record<OrderStatus, string>> = {
  new: "Start cooking",
  preparing: "Food ready",
  ready: "Served",
};

/** One step forward, or null at the end of the line or off it.
 *
 *  ⚠️ A COLLECTION SKIPS `out_for_delivery`, AND THE BACKEND ALREADY ALLOWS IT:
 *  `OrderService._ALLOWED` permits forward skips, so `ready -> completed` is a
 *  move the service accepts. `tests/orders/test_lifecycle_states.py` asserts
 *  this function only ever offers transitions the service will take, so the two
 *  have to keep agreeing — a skip is safe, an invention is not. */
export function nextStatus(
  current: OrderStatus,
  mode: FulfilmentMode = "delivery",
): OrderStatus | null {
  // ⚠️ DINE-IN SKIPS `out_for_delivery` FOR A COLLECTION'S REASON, not by
  // analogy: nothing goes out. `OrderService._ALLOWED` permits forward skips,
  // so `ready -> completed` is a move the service accepts in both modes.
  if (mode !== "delivery" && current === "ready") return "completed";
  const index = ORDER_LIFECYCLE.indexOf(current);
  if (index === -1 || index + 1 >= ORDER_LIFECYCLE.length) return null;
  return ORDER_LIFECYCLE[index + 1];
}

/**
 * A restaurant may cancel an order it cannot fulfil, but only before it has
 * left the shop. Stricter still on the diner's side — see
 * `DINER_CANCELLABLE_FROM` in `backend/app/orders/lifecycle.py`.
 */
export function isCancellable(current: OrderStatus): boolean {
  return current === "new" || current === "preparing" || current === "ready";
}

export type OrderItem = {
  id: number;
  name: string;
  price_paise: number;
  qty: number;
  spice: string | null;
  line_total_paise: number;
};

export type DeliveryStatus =
  | "pending"
  | "quoted"
  | "booked"
  | "assigned"
  | "picked_up"
  | "delivered"
  | "cancelled"
  | "failed";

// The courier carrying an order. A SEPARATE lifecycle from OrderStatus, and
// the console shows both because they answer different questions: how the
// kitchen is doing, and where the driver is.
export type Delivery = {
  provider: string | null;
  status: DeliveryStatus;
  tracking_url: string | null;
  courier_name: string | null;
  courier_phone: string | null;
  pickup_eta: string | null;
  dropoff_eta: string | null;
  quoted_fee_paise: number | null;
  booked_fee_paise: number | null;
  last_error: string | null;
  attempts: number;
};

export type Order = {
  id: number;
  code: string;
  diner_wa_id: string;
  diner_name: string | null;
  status: OrderStatus;
  subtotal_paise: number;
  tax_paise: number;
  delivery_paise: number;
  total_paise: number;

  // Null on every order placed before delivery addresses existed, and on
  // anything the stdlib demo agent places. The card renders the absence.
  /** Delivery or takeaway. ⚠️ NOT DERIVABLE FROM THE ADDRESS BELOW — a
   *  delivery nobody could geocode also arrives with a null address, and
   *  reading the absence as "collection" hides the rider controls on an order
   *  that needs one. */
  fulfilment_mode: FulfilmentMode;
  /** Which table a dine-in round came from, and the sitting it belongs to.
   *  Null on every delivery and collection order. */
  table_label: string | null;
  table_sitting_id: number | null;
  delivery_address_text: string | null;
  delivery_address: Record<string, string> | null;
  delivery_lat: number | null;
  delivery_lng: number | null;

  // Null unless a courier was asked for — which is every order on a restaurant
  // that has not connected one. The card renders the absence, not an empty
  // courier row.
  //
  // This is also where the tracking link lives, and the reason it is not sent
  // to the diner: a courier is assigned hours after they last typed anything,
  // and outside Meta's 24-hour window a free-form message is never attempted.
  // The restaurant reads it out until an approved template exists.
  delivery: Delivery | null;

  // The restaurant's OWN rider, when this kitchen carries its own orders.
  // Mutually exclusive with `delivery` above — never both, often neither.
  // See `OrderRun`.
  run: OrderRun | null;

  /** How this order ended, when it ended badly. Both null while it is alive,
   *  and the server writes them together or not at all.
   *
   *  ⚠️ THE THREE ANSWERS ARE DIFFERENT THINGS TO SEE. A diner changed their
   *  mind; the kitchen turned it down and said why; or `app/orders/sla.py`
   *  swept it because nobody ever accepted it. The last is the row a
   *  restaurant most needs to look at, and until §171 the console had no way
   *  of finding it.
   *
   *  ⚠️ **`cancellation_reason` IS `string`, NOT `RejectionReason`, AND THE
   *  ENUM HERE WAS A 500 IN PRODUCTION.** The column is free text: the SLA
   *  sweeper writes whole sentences ("restaurant did not respond in time") and
   *  `OrderService.cancel` takes an arbitrary string. Only the console's own
   *  rejection path writes one of the five. See `OrderOut` in
   *  `app/schemas/order.py` — one unparseable row lost the entire board.
   *  `rejectionLabel` maps the five it knows and passes anything else through
   *  as written. */
  cancelled_by: CancelledBy | null;
  cancellation_reason: string | null;

  is_demo: boolean;
  created_at: string;
  completed_at: string | null;
  items: OrderItem[];
};

export type TopItem = { name: string; qty: number; revenue_paise: number };

export type AnalyticsSummary = {
  orders_total: number;
  orders_new: number;
  orders_completed: number;
  revenue_paise: number;
  average_order_paise: number;
  top_items: TopItem[];
};

export class ApiError extends Error {
  readonly status: number;

  constructor(message: string, status: number) {
    super(message);
    this.name = "ApiError";
    this.status = status;
  }
}

type FastApiDetail = { msg?: string; loc?: (string | number)[] };

/** FastAPI returns `detail` as a string for HTTPException and an array for 422. */
function messageFrom(body: unknown, status: number): string {
  const detail = (body as { detail?: unknown } | null)?.detail;

  if (typeof detail === "string") return detail;

  if (Array.isArray(detail) && detail.length > 0) {
    const first = detail[0] as FastApiDetail;
    const field = first.loc?.at(-1);
    const msg = first.msg?.replace(/^Value error, /, "") ?? "Invalid input";
    return field && field !== "body" ? `${String(field)}: ${msg}` : msg;
  }

  return `Something went wrong (${status})`;
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  let response: Response;

  // FormData must set its own Content-Type: the header carries a generated
  // multipart boundary, and forcing application/json here makes the server
  // unable to parse the upload at all.
  const isFormData = init?.body instanceof FormData;

  try {
    response = await fetch(`${API_URL}${path}`, {
      ...init,
      credentials: "include",
      headers: {
        ...(isFormData ? {} : { "Content-Type": "application/json" }),
        ...init?.headers,
      },
    });
  } catch {
    throw new ApiError(
      "Can't reach the server. Is the backend running on port 8000?",
      0,
    );
  }

  if (response.status === 204) return undefined as T;

  const body = await response.json().catch(() => null);
  if (!response.ok) throw new ApiError(messageFrom(body, response.status), response.status);

  return body as T;
}

// `signup()` was deleted with `POST /api/auth/signup` on 2026-08-27, and
// `login()` with `POST /api/auth/login` on 2026-09-03 (README §76). Nothing
// self-serve creates a console account: a restaurant's is created by the
// Embedded Signup that connects it, a NOKVO staff account by an ultraadmin in
// `/ultra` or `python -m app.promote --create`. There is no password left
// anywhere for a login form to send — see `googleLogin` and `googleMfa`
// below for how staff sign in now, and `requestWhatsAppCode` /
// `verifyWhatsAppCode` for owners.

// ------------------------------------------------------------ second factor

export type MfaStatus = {
  required: boolean;
  enrolled: boolean;
  grace_ends_at: string | null;
  recovery_codes_left: number;
};

export type MfaEnrolment = {
  uri: string;
  secret: string;
  recovery_codes: string[];
};

export const mfaStatus = () => request<MfaStatus>("/api/auth/mfa");

// ------------------------------------------------------------------- terms

export type Terms = { version: string; markdown: string };

export type Agreement = Terms & {
  restaurant_name: string;
  plan_code: string | null;
  already_accepted: boolean;
};

export type Accepted = {
  version: string;
  accepted_at: string;
  restaurant_name: string;
};

/** The contract as it stands. Public — a restaurant's lawyer should be able to
 *  read it before anyone is asked to sign. */
export const terms = () => request<Terms>("/api/terms");

// -------------------------------------------------------------------- plans

/** The five plans, as the pricing sheet states them. Mirrors
 *  `backend/app/models/plan.py` — kept here rather than fetched because it is a
 *  closed list that changes with a deploy, and the picker should render before
 *  any network call resolves. */
export type Plan = {
  code: string;
  months: number;
  label: string;
  unlock: string;
  perks: string[];
  priority: boolean;
};

/** The most a rep may agree to, and the price every plan quoted when there was
 *  only one. ⚠️ THE CEILING — a rep can now agree anything down to
 *  `MIN_MONTHLY_PAISE`, per restaurant, during onboarding. The plans still do
 *  not differ in price; the DEAL does. See `app/models/plan.py`. */
export const MONTHLY_PAISE = 750_000;

/** The least a rep may agree to. ⚠️ MIRRORED, NOT AUTHORITATIVE — the API
 *  refuses anything outside this range independently, because this figure is
 *  registered on a mandate the bank honours for the whole term. */
export const MIN_MONTHLY_PAISE = 250_000;

export const monthlyWithinBounds = (paise: number): boolean =>
  Number.isInteger(paise) &&
  paise >= MIN_MONTHLY_PAISE &&
  paise <= MONTHLY_PAISE;

export const PLANS: Plan[] = [
  {
    code: "basic_1",
    months: 1,
    label: "1 Month",
    unlock: "Basic",
    perks: ["Nokvo Dine access"],
    priority: false,
  },
  {
    code: "marketing_3",
    months: 3,
    label: "3 Months",
    unlock: "Marketing",
    perks: [
      "Restaurant marketed at least once per week",
      "Marketing through the Nokvo Dine WhatsApp network",
      "Customer activity/performance analytics",
    ],
    priority: false,
  },
  {
    code: "reminders_6",
    months: 6,
    label: "6 Months",
    unlock: "Marketing + Reminders",
    perks: [
      "Restaurant marketed at least twice per week",
      "Order reminders at least twice per week to eligible customers",
      "Customer activity/performance analytics",
    ],
    priority: false,
  },
  {
    code: "visibility_9",
    months: 9,
    label: "9 Months",
    unlock: "Visibility + Priority",
    perks: [
      "Top placement/listing on Nokvo Dine website",
      "Featured on Nokvo's Instagram",
      "Priority Recommendation in relevant results",
      "Twice-weekly marketing and reminders",
      "Customer activity/performance analytics",
    ],
    priority: true,
  },
  {
    code: "growth_12",
    months: 12,
    label: "12 Months",
    unlock: "Full Growth Package",
    perks: [
      "At least 2x weekly marketing",
      "At least 2x weekly order reminders",
      "Customer activity/performance analytics",
      "Top website placement",
      "Instagram feature",
      "Priority Recommendation",
      "3 professionally shot reels per year",
      "Reels published on Nokvo's social platforms",
      "Restaurant receives the final video files",
      "Video/reel content featured on Nokvo website",
      "Professional menu photo catalogue 3x per year",
    ],
    priority: true,
  },
];

// ---------------------------------------------------------------- documents

export type DocumentKind = "incorporation" | "business_pan" | "gstin";
export type BusinessType = "company" | "sole_proprietor";

export type StagedDocument = {
  handle: string;
  kind: DocumentKind;
  filename: string | null;
  size_bytes: number;
  content_type: string;
};

export type RestaurantDocument = {
  id: number;
  kind: DocumentKind;
  filename: string | null;
  content_type: string;
  size_bytes: number;
  uploaded_at: string;
  uploaded_by: string | null;
  verified_at: string | null;
  verified_by: string | null;
  rejected_reason: string | null;
};

/** Upload a KYC document before the restaurant exists. Returns a signed handle
 *  the create call redeems — see `backend/app/kyc/staging.py`. */

// ------------------------------------------------- the pictures /dine shows
//
// ⚠️ **THE DISPLAY HALF PREDATES THESE ROUTES.** `Cover.tsx` has read
// `cover_image_url` since §64 and `RestaurantPage.tsx` has drawn
// `gallery_image_urls` as "Inside <name>"; until §219 the only writer was a
// staff-only PATCH that took a URL rather than a file, so an owner with a
// photograph on their phone had no path at all.

export type RestaurantPhotos = {
  /** The one picture this kitchen is IDENTIFIED by — what a card renders and
   *  what a diner recognises in a rail of twelve.
   *
   *  ⚠️ NOT THE FIRST GALLERY PHOTO, and the server keeps them apart. Folding
   *  them together would make a restaurant's identity change because somebody
   *  reordered a gallery. Null is a designed state: `Cover.tsx` has tiers for
   *  a kitchen with no photograph. */
  cover_image_url: string | null;
  /** The room, the counter, the front, the people. Ordered as sent; index 0
   *  shows first. ⚠️ NOT A FALLBACK FOR THE COVER — a picture chosen to sit
   *  third in a gallery was not chosen to be the thing the kitchen is known
   *  by. */
  gallery_image_urls: string[];
  /** How many more the gallery will take. ⚠️ FROM THE SERVER rather than a
   *  `MAX_GALLERY` copy here, which would drift from the cap the API actually
   *  enforces. */
  gallery_slots_left: number;
};

export const getPhotos = () => request<RestaurantPhotos>("/api/photos");

function photoBody(file: File): FormData {
  const body = new FormData();
  body.append("file", file);
  return body;
}

export const uploadCoverPhoto = (file: File) =>
  request<RestaurantPhotos>("/api/photos/cover", {
    method: "POST",
    body: photoBody(file),
  });

export const removeCoverPhoto = () =>
  request<RestaurantPhotos>("/api/photos/cover", { method: "DELETE" });

export const addGalleryPhoto = (file: File) =>
  request<RestaurantPhotos>("/api/photos/gallery", {
    method: "POST",
    body: photoBody(file),
  });

/** ⚠️ **BY URL AND BY POST, BOTH DELIBERATE.** An index is a position in a list
 *  this tab read earlier, and a second tab — or the owner's own next upload —
 *  moves it; a DELETE carrying a body is permitted and widely mishandled, and
 *  the one thing this request must not do is arrive without the field naming
 *  which photo. Removing one that is already gone succeeds. */
export const removeGalleryPhoto = (url: string) =>
  request<RestaurantPhotos>("/api/photos/gallery/remove", {
    method: "POST",
    body: JSON.stringify({ url }),
  });


export async function stageDocument(
  kind: DocumentKind,
  file: File,
): Promise<StagedDocument> {
  const form = new FormData();
  form.append("kind", kind);
  form.append("file", file);
  // No Content-Type header: the browser must set the multipart boundary, and
  // setting it by hand produces a body the server cannot parse.
  return request<StagedDocument>("/api/admin/documents/stage", {
    method: "POST",
    body: form,
  });
}

export const restaurantDocuments = (restaurantId: number) =>
  request<RestaurantDocument[]>(
    `/api/admin/restaurants/${restaurantId}/documents`,
  );

export const documentLink = (documentId: number) =>
  request<{ url: string; expires_in_seconds: number }>(
    `/api/admin/documents/${documentId}/link`,
  );

export const verifyDocument = (
  documentId: number,
  verified: boolean,
  reason?: string,
) =>
  request<RestaurantDocument>(`/api/admin/documents/${documentId}/verify`, {
    method: "POST",
    body: JSON.stringify({ verified, reason }),
  });

/** What the owner opens on their own phone. */
export const agreement = (token: string) =>
  request<Agreement>(`/api/terms/${encodeURIComponent(token)}`);

export const acceptTerms = (token: string, name: string) =>
  request<Accepted>(`/api/terms/${encodeURIComponent(token)}/accept`, {
    method: "POST",
    body: JSON.stringify({ name }),
  });

/** ⚠️ REPLACES ANY EXISTING ENROLMENT, and returns the only readable copy of
 *  the secret and the recovery codes that will ever exist. Ask before calling. */
export const mfaEnrol = () =>
  request<MfaEnrolment>("/api/auth/mfa/enrol", { method: "POST" });

export const mfaConfirm = (code: string) =>
  request<MfaStatus>("/api/auth/mfa/confirm", {
    method: "POST",
    body: JSON.stringify({ code }),
  });

export const logout = () => request<void>("/api/auth/logout", { method: "POST" });

export const me = () => request<User>("/api/auth/me");

// `setPassword()` was deleted with `PUT /api/auth/password` on 2026-09-03
// (README §76) — there is no password anywhere in this system any more.

// ----------------------------------------------------------- whatsapp sign-in

/** Whether a code can actually be delivered on this deployment. False when no
 *  approved template is configured — the console then says so rather than
 *  accepting a number and silently sending nothing. */
export const whatsappLoginConfig = () =>
  request<{ ready: boolean }>("/api/auth/whatsapp/config");

/** Ask for a code. ALWAYS succeeds, whatever the number — the server answers
 *  identically for a known number, an unknown one and a delivery failure, so
 *  this endpoint cannot be used to discover which numbers run restaurants. */
export const requestWhatsAppCode = (phone: string) =>
  request<{ sent: boolean; expires_in_minutes: number }>(
    "/api/auth/whatsapp/request",
    { method: "POST", body: JSON.stringify({ phone }) },
  );

export const verifyWhatsAppCode = (phone: string, code: string) =>
  request<User>("/api/auth/whatsapp/verify", {
    method: "POST",
    body: JSON.stringify({ phone, code }),
  });

// ------------------------------------------------------------ facebook login

/** What the login page needs to open Meta's popup. Public and served rather
 *  than baked into the build, for the same reason `SignupConfig` is: the test
 *  app and the production app are different ids. */
export type FacebookConfig = {
  app_id: string;
  graph_version: string;
  /** `public_profile` — identity only, no business permissions. */
  scope: string;
  ready: boolean;
};

export const getFacebookConfig = () =>
  request<FacebookConfig>("/api/auth/facebook/config");

/** Sign in with Facebook. The `code` is single-use and worth nothing without
 *  the app secret; the server mints the token and derives the identity. */
export const facebookLogin = (code: string) =>
  request<User>("/api/auth/facebook", {
    method: "POST",
    body: JSON.stringify({ code }),
  });

// `linkFacebook()` and `unlinkFacebook()` were deleted with
// `POST`/`DELETE /api/auth/facebook/link` on 2026-09-03 (README §76) —
// staff manage nothing about their own credentials any more, since there is
// nothing left to link, unlink, or set a fallback for. Google IS the
// credential, and `POST /api/ultra/staff/{id}/email` is how an ultraadmin
// re-points one that has changed — see `reprovisionStaff` below.

// -------------------------------------------------------------- google login
//
// README §74/§76. HOW NOKVO STAFF SIGN IN NOW, AND THE ONLY WAY. Never
// offered to restaurant accounts — `AuthForm` never renders `GoogleButton` on
// that half of the page, and the server refuses a non-staff identity
// regardless.

/** What the login page needs to open Google's popup. Public and served
 *  rather than baked into the build, same reasoning as `FacebookConfig`. */
export type GoogleConfig = {
  client_id: string;
  scope: string;
  ready: boolean;
};

export const getGoogleConfig = () =>
  request<GoogleConfig>("/api/auth/google/config");

/** Either a finished sign-in, or the second factor still owed. Exactly one
 *  branch is populated — a discriminated union rather than two optional
 *  fields, so a caller cannot forget to check which one arrived. */
export type GoogleSignInResult =
  | { done: true; user: User }
  | { done: false; pending: string };

/**
 * Sign in with Google. `code` is single-use and worth nothing without the
 * client secret; the server exchanges it and verifies the identity.
 *
 * ⚠️ NOT `request<User>`, ON PURPOSE. The password flow's "code needed" is a
 * 428 with a plain-string reason, because the browser just resubmits the
 * whole form. That cannot work here: Google's authorization code is
 * single-use and already spent by the time somebody reaches for their phone.
 * So a 428 here carries a `{ pending }` body instead — proof that identity
 * was already established — and `request()`'s generic error path only ever
 * reads a `detail` string, which this response does not have. This function
 * reads the 428 body itself rather than teaching the shared helper a special
 * case for one caller.
 */
export async function googleLogin(code: string): Promise<GoogleSignInResult> {
  const response = await fetch(`${API_URL}/api/auth/google`, {
    method: "POST",
    credentials: "include",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ code }),
  });

  const body = await response.json().catch(() => null);

  if (response.status === 428) {
    const pending = (body as { pending?: string } | null)?.pending;
    if (!pending) {
      throw new ApiError(messageFrom(body, response.status), response.status);
    }
    return { done: false, pending };
  }

  if (!response.ok) {
    throw new ApiError(messageFrom(body, response.status), response.status);
  }

  return { done: true, user: body as User };
}

/** The second step, once `googleLogin` has returned `{ done: false }`.
 *  `pending` proves identity was already established; it is not a session
 *  and buys nothing on its own — see `app/core/security.py:
 *  create_mfa_pending_token` on the backend. */
export const googleMfa = (pending: string, code: string) =>
  request<User>("/api/auth/google/mfa", {
    method: "POST",
    body: JSON.stringify({ pending, code }),
  });

// ---------------------------------------------------------------- menu

export const getMenu = () => request<MenuCategory[]>("/api/menu");

export const createCategory = (title: string) =>
  request<MenuCategory>("/api/menu/categories", {
    method: "POST",
    body: JSON.stringify({ title }),
  });

export const updateCategory = (id: number, title: string) =>
  request<MenuCategory>(`/api/menu/categories/${id}`, {
    method: "PATCH",
    body: JSON.stringify({ title }),
  });

export const deleteCategory = (id: number) =>
  request<void>(`/api/menu/categories/${id}`, { method: "DELETE" });

/** Returns the whole reordered list — a move renumbers every sibling. */
export const moveCategory = (id: number, direction: "up" | "down") =>
  request<MenuCategory[]>(`/api/menu/categories/${id}/move`, {
    method: "POST",
    body: JSON.stringify({ direction }),
  });

export type MenuItemInput = {
  /** Set to move the item into another section. */
  category_id?: number;
  name: string;
  price_paise: number;
  description?: string | null;
  veg?: boolean;
  spice?: string | null;
  popular?: boolean;
  available?: boolean;
  calories?: number | null;
  protein_g?: string | null;
  carbs_g?: string | null;
  fat_g?: string | null;
  ingredients?: string[];
  tags?: string[];
  /** Replaced wholesale when present, left alone when absent — the dialog holds
   *  the whole list locally and sends it back on save. `[]` clears them.
   *
   *  Note this type deliberately still omits `customizable`: that field is the
   *  legacy spice flag, now mirrored by a real group, and nothing in the console
   *  should be writing it. */
  option_groups?: MenuOptionGroupInput[];
};

export const createMenuItem = (body: MenuItemInput & { category_id: number }) =>
  request<MenuItem>("/api/menu/items", {
    method: "POST",
    body: JSON.stringify(body),
  });

export const updateMenuItem = (id: number, body: Partial<MenuItemInput>) =>
  request<MenuItem>(`/api/menu/items/${id}`, {
    method: "PATCH",
    body: JSON.stringify(body),
  });

export const deleteMenuItem = (id: number) =>
  request<void>(`/api/menu/items/${id}`, { method: "DELETE" });

export const uploadMenuItemImage = (id: number, file: File) => {
  const form = new FormData();
  form.append("file", file);
  // request() detects FormData and leaves Content-Type to the browser.
  return request<MenuItem>(`/api/menu/items/${id}/image`, {
    method: "POST",
    body: form,
  });
};

export const deleteMenuItemImage = (id: number) =>
  request<MenuItem>(`/api/menu/items/${id}/image`, { method: "DELETE" });

// -------------------------------------------------------------- portions
//
// Portions are NOT part of `MenuItemInput`, deliberately: every movement of a
// counter is ledgered server-side, and a field on the item form would be the
// one write with no ledger row behind it. See `app/schemas/menu.py`.

export type MovementReason =
  | "prep"
  | "topup"
  | "waste"
  | "sale"
  | "restock"
  | "untracked"
  | "correction";

/** Only these three can be filed from the console. `sale` and `restock` belong
 *  to the ordering path and name an order; `prep` and `untracked` are absolute
 *  and go through `setPortions`. */
export type AdjustReason = "topup" | "waste" | "correction";

export type InventoryMovement = {
  id: number;
  menu_item_id: number;
  delta: number;
  balance_after: number | null;
  reason: MovementReason;
  order_id: number | null;
  actor: string;
  note: string | null;
  created_at: string;
};

/** Today's prep. A number sets the counter and switches the dish on; `0` means
 *  "I have none" and switches it off; `null` stops counting this dish, which is
 *  how every dish behaved before portions existed. */
export const setPortions = (id: number, portions: number | null) =>
  request<MenuItem>(`/api/menu/items/${id}/portions`, {
    method: "PUT",
    body: JSON.stringify({ portions }),
  });

/** A mid-service nudge. `delta` is signed, and its sign has to agree with the
 *  reason — the server refuses a negative topup rather than guessing, because a
 *  dropped minus sign would silently inflate stock somebody just binned. */
export const adjustPortions = (
  id: number,
  delta: number,
  reason: AdjustReason,
  note?: string,
) =>
  request<MenuItem>(`/api/menu/items/${id}/portions/adjust`, {
    method: "POST",
    body: JSON.stringify({ delta, reason, note: note || null }),
  });

export const getPortionMovements = (id: number) =>
  request<InventoryMovement[]>(`/api/menu/items/${id}/portions/movements`);

// ---------------------------------------------------------------- orders

export const getOrders = (status?: OrderStatus) =>
  request<Order[]>(`/api/orders${status ? `?status=${status}` : ""}`);

/**
 * Why a kitchen turned an order down.
 *
 * Mirrors `RejectionReason` in `app/models/order.py`, which maps each one to
 * the sentence the diner actually receives. The API REFUSES a cancellation
 * with no reason (422), so this is not decoration — an order cannot be
 * rejected without one.
 */
/** Who ended an order. Mirrors `CancelledBy` in `app/models/order.py`. */
export type CancelledBy = "diner" | "restaurant" | "system";

export type RejectionReason =
  | "out_of_stock"
  | "too_busy"
  | "closing"
  | "cannot_deliver"
  | "other";

export const setOrderStatus = (
  id: number,
  status: OrderStatus,
  reason?: RejectionReason,
) =>
  request<Order>(`/api/orders/${id}`, {
    method: "PATCH",
    body: JSON.stringify(reason ? { status, reason } : { status }),
  });

// ---------------------------------------------------------------- analytics

export const getAnalytics = () =>
  request<AnalyticsSummary>("/api/analytics/summary");

// ---------------------------------------------------------------- whatsapp
//
// The console's view of its own WhatsApp connection. Nothing here carries a
// credential: `waba_id` and `phone_number_id` are identifiers that appear in
// every webhook payload, but the token they authorise never leaves the server.

export type ConnectionStatus =
  | "not_connected"
  | "pending"
  | "link_sent"
  | "awaiting_meta"
  | "live"
  // Coexistence: Meta detached the Cloud API companion because the owner
  // changed phone or reinstalled the app, and is reattaching it. Sends are
  // paused meanwhile; nobody needs to do anything.
  | "reconnecting"
  | "suspended"
  | "migrating"
  | "retired";

export type WhatsAppConnection = {
  connected: boolean;
  status: ConnectionStatus;
  provider: string;
  onboarding_method: string;

  waba_id: string | null;
  phone_number_id: string | null;
  display_phone_number: string | null;
  verified_name: string | null;

  quality_rating: string | null;
  messaging_limit: string | null;

  signup_url: string | null;
  subscription_verified: boolean;
  portable: boolean;
  last_error: string | null;

  went_live_at: string | null;

  // The owner's own kill switch. True (talking) when there is no account row
  // yet — see the backend's `ConnectionOut.bot_enabled`.
  bot_enabled: boolean;
};


export const getWhatsAppConnection = () =>
  request<WhatsAppConnection>("/api/whatsapp/connection");

export const setWhatsAppBot = (enabled: boolean) =>
  request<WhatsAppConnection>("/api/whatsapp/bot", {
    method: "PATCH",
    body: JSON.stringify({ bot_enabled: enabled }),
  });




// ------------------------------------------------------- whatsapp catalog
//
// What is in the restaurant's Meta catalog and — more usefully — what is not.
// Read from the backend's own `catalog_products` table, so the page does not
// depend on Meta being reachable.

export type CatalogDish = {
  retailer_id: string;
  name: string;
  state: string;
  reason: string | null;
};

export type CatalogState = {
  connected: boolean;
  catalog_id: string | null;
  commerce_enabled: boolean;
  synced: number;
  missing: CatalogDish[];
};

export const getCatalogState = () =>
  request<CatalogState>("/api/whatsapp/catalog");


// ---------------------------------------------------------------- admin
//
// NOKVO staff only. Every function here takes `restaurantId` as its FIRST
// positional argument, without exception — the merchant client derives its
// tenant from the session and has no such parameter, so a call site that
// forgot one becomes a TypeScript error rather than a request against
// whichever restaurant happened to be in scope.
//
// The backend enforces this independently: `/api/admin/*` sits behind a
// router-level superadmin guard, and a test walks the assembled app to prove
// no route escaped it.

/** One row of the staff list. Deliberately lean — no owner_phone, no revenue,
 *  no order data. Every field here is a field that leaks if this surface is
 *  ever compromised. */
export type AdminRestaurantRow = {
  id: number;
  slug: string;
  name: string;
  cuisine: string | null;
  whatsapp_phone: string | null;
  accepts_orders: boolean;
  is_demo: boolean;
  created_at: string;
  whatsapp: WhatsAppConnection | null;
};

export type AdminRestaurantDetail = {
  bank_ifsc: string | null;
  bank_account_holder: string | null;
  cashfree_vendor_id: string | null;
  id: number;
  slug: string;
  name: string;
  business_type: BusinessType;
  cuisine: string | null;
  hours: string | null;
  delivery_area: string | null;
  delivery_fee_paise: number;
  min_order_paise: number;
  tax_rate: number;
  prep_time_minutes: number;
  acceptance_sla_minutes: number;
  opens_at: string | null;
  closes_at: string | null;
  timezone: string;
  accepts_orders: boolean;
  max_concurrent_orders: number;
  latitude: number | null;
  longitude: number | null;
  /** How far this kitchen delivers, in km. Null means no check — which is what
   *  every restaurant had before the field existed. */
  delivery_radius_km: number | null;
  /** The photograph this kitchen is shown by on the `/dine` marketplace.
   *  Null is the common case and is designed for — the card falls back to a
   *  dish photo, then to a typographic cover. */
  cover_image_url: string | null;
  /** Up to five more pictures of the same kitchen, in the order to show them.
   *
   *  ⚠️ NOT A FALLBACK FOR THE COVER, and the cover is not element zero of it.
   *  The cover is the one picture a kitchen is identified by; these are the
   *  rest of the room. Always an array — empty is the common case.
   *
   *  ⚠️ COLLECTED, NOT YET RENDERED. Nothing on the marketplace shows these
   *  today; they are stored so they exist the day a gallery does. */
  gallery_image_urls: string[];
  /** The GST registration. All three are needed before a tax invoice can be
   *  issued — an incomplete one is not a lesser document, it is one a
   *  recipient cannot rely on. Null means this kitchen's diners get order
   *  receipts instead, which is deliberate, not degraded. */
  gstin: string | null;
  /** The business's PAN as ten characters — the number, not the scanned card.
   *  A GSTIN embeds it at characters 3-12, so when both are present the API
   *  refuses a pair that disagrees. */
  business_pan: string | null;
  legal_name: string | null;
  registered_address: string | null;
  /** The delivery router is OFF: the restaurant's own rider carries the food,
   *  so no courier is quoted, booked, or recorded. Not the same as a flat fee,
   *  which still routes and has the restaurant absorb the difference. */
  self_delivery: boolean;
  /** What they charge for their own rider PER KILOMETRE, in paise, capped at
   *  {@link SELF_DELIVERY_PER_KM_CAP_PAISE}.
   *
   *  ⚠️ A RATE, NOT A BILL (README §146). What a diner pays is this times the
   *  straight-line distance from the kitchen to their door, worked out by the
   *  server at checkout — the console never multiplies it.
   *
   *  ⚠️ `null` means NEVER CONFIGURED and is not the same as `0`, which is a
   *  real choice — free delivery. Null charges nobody, and the console opens
   *  straight into the editor when it sees one. */
  self_delivery_per_km_paise: number | null;
  /** The diner pays the advertised delivery fee and the RESTAURANT absorbs the
   *  gap to the courier's actual quote. Still routes through a courier, which
   *  is what separates it from `self_delivery`. */
  flat_delivery_fee: boolean;
  /** This kitchen covers NOKVO's per-order fee instead of its diners.
   *
   *  ⚠️ READ-ONLY on the staff surface — the owner sets it from their own
   *  console. Staff see it because "why is this restaurant's share a platform
   *  fee light" is a support question and this is the answer. */
  fee_borne_by_restaurant: boolean;
  whatsapp_phone: string | null;
  owner_phone: string | null;
  /** Who answers diners when something goes wrong.
   *
   *  ⚠️ The email is collected but nothing sends to it yet — there is no mail
   *  vendor on this deployment, so a ticket reaches the restaurant through the
   *  console and nowhere else. */
  support_name: string | null;
  support_email: string | null;
  /** What the kitchen calls itself. Read by discovery, not decoration —
   *  matched against a diner's words alongside name, cuisine and area. */
  tags: string[];
  is_demo: boolean;
  created_at: string;
};

/** The signed-in kitchen's settlement details; the account number is write-only. */
// ---------------------------------------------------------------- the fee
//
// Who pays NOKVO's per-order fee: the diner, or the kitchen. When the kitchen
// bears it the diner is never charged it and never shown it — see
// `app/models/restaurant.py:fee_borne_by_restaurant`.

export type PricingSettings = {
  fee_borne_by_restaurant: boolean;
  /** ⚠️ FROM THE SERVER, NEVER HARD-CODED HERE. The figures appear in a pricing
   *  sheet a restaurant has signed, so a copy in the frontend that drifts from
   *  the backend is a billing dispute rather than a cosmetic bug.
   *
   *  ⚠️ TWO OF THEM SINCE §187 — a collection is cheaper, because it never
   *  reaches a courier. Named for their modes rather than one being `the` fee:
   *  an unqualified `platform_fee_paise` rendered on a collection would be
   *  ₹2.50 wrong and look entirely correct. */
  delivery_platform_fee_paise: number;
  takeaway_platform_fee_paise: number;
  /** NOKVO's fee on a dine-in SITTING. ⚠️ ONCE PER SITTING, NOT PER ROUND
   *  (§190) — three courses at one table are three orders and one fee, so copy
   *  must not say "per order" about this one. */
  dine_in_platform_fee_paise: number;
  /** The subtotal a sitting clears before the fee is due at all. */
  dine_in_fee_from_paise: number;
  /** Whether this kitchen serves tables, so the card can stay silent about
   *  dine-in on a delivery-only one. */
  dine_in_enabled: boolean;
};

/** The kitchen's clock: when it takes orders, and how long it takes
 *  (README §206, §207).
 *
 *  ⚠️ **`hours` IS READ-ONLY AND DERIVED.** It is the sentence a diner is shown
 *  in the greeting; the server builds it from the two times so the line a diner
 *  reads and the window the bot enforces cannot disagree. A field for it would
 *  let a restaurant advertise hours it does not keep. */
export type HoursSettings = {
  /** "HH:MM:SS", or null for "not configured" — which means always open. */
  opens_at: string | null;
  closes_at: string | null;
  /** "11am – 11pm", "24 hours", or null. Derived; never sent. */
  hours: string | null;
  /** Minutes from accepting an order to the food being ready. */
  prep_time_minutes: number;
  /** Whether the kitchen is open at this moment, in its own timezone. */
  open_now: boolean;
  timezone: string;
};

export const getHours = () => request<HoursSettings>("/api/hours");

/** ⚠️ **BOTH TIMES OR NEITHER — the server refuses one alone.** One time cannot
 *  answer "is it open?", and `admission.is_open_at` reads a half-saved pair as
 *  always open, so it would look configured and behave as though it were not.
 *
 *  ⚠️ **AND `prep_time_minutes` IS ALWAYS SENT**, because the row cannot hold
 *  null for it — so the body is the whole picture rather than a patch with two
 *  different meanings of null. */
export const setHours = (
  opens_at: string | null,
  closes_at: string | null,
  prep_time_minutes: number,
) =>
  request<HoursSettings>("/api/hours", {
    method: "PATCH",
    body: JSON.stringify({ opens_at, closes_at, prep_time_minutes }),
  });

export const getPricing = () => request<PricingSettings>("/api/pricing");

/** Move the fee between the diner and the kitchen.
 *
 *  Applies to FUTURE orders only — every order already placed froze the answer
 *  onto its own row, so nothing here can restate a bill somebody has paid. */
export const setFeeBearer = (fee_borne_by_restaurant: boolean) =>
  request<PricingSettings>("/api/pricing", {
    method: "PATCH",
    body: JSON.stringify({ fee_borne_by_restaurant }),
  });

// ------------------------------------------------------------- dining tables
//
// The tables a diner can sit at, and the QR codes printed on them. README §189.
// The code is minted by the server and is never sent from here: a code the
// backend's scanner cannot recognise is a sticker nobody can use.

/** A table's money (README §210).
 *
 *  ⚠️ **THREE FIELDS BECAUSE A TABLE HAS THREE MONEY STATES**, and staff act
 *  differently in each: food ordered and unbilled (settle it), a bill sent and
 *  unpaid (wait), a bill paid (clear the table). One amount with no state reads
 *  as "₹1,280" to somebody who cannot tell whether to chase it. */
export type TableMoney = {
  /** Rounds nobody has paid for, derived from the orders. Zero once settled,
   *  and zero while the running tab is off — a pay-per-round deployment
   *  reports nothing here rather than a number that means something else. */
  owed_paise: number;
  /** What the bill asked for, once staff hit Settle. Null before that. */
  billed_paise: number | null;
  /** True once the money actually arrived — keyed on the capture, not on the
   *  bill having been sent. */
  paid: boolean;
};

export type Table = {
  id: number;
  /** What the restaurant calls it — "7", "Patio 2". Unique per restaurant,
   *  because a kitchen with two Table 7s has a ticket nobody can deliver. */
  label: string;
  /** `TBL` + five characters. Shown so an owner can read their own code off
   *  the screen when a sticker is scuffed. */
  code: string;
  active: boolean;
  created_at: string;
  /** The table's money, or null on a free table.
   *
   *  ⚠️ **NULL RATHER THAN ZEROES.** `paid: false` and `owed: 0` are both true
   *  of a table nobody is sitting at, and they read as a statement about a
   *  visit — which is how a console comes to show "unpaid" beside an empty
   *  table. */
  money: TableMoney | null;
  /** The `wa.me` link this table's QR encodes.
   *
   *  ⚠️ NULL WHEN THE RESTAURANT HAS NOT CONNECTED A WHATSAPP NUMBER, and the
   *  card must say so rather than print a code. A QR built without a number
   *  opens a chat with nobody, and a sticker is laminated and stuck to
   *  furniture — a wrong one is expensive to withdraw. */
  wa_link: string | null;
  /** The open sitting at this table, if a group is there now (§190). The one
   *  piece of live state on an otherwise static page: a row changes when an
   *  owner renames it, this changes when diners sit down. */
  open_sitting_id: number | null;
  /** How many phones are at it. A count rather than the numbers — "3 seated"
   *  is what a floor manager wants, and a list of diners' phone numbers is not
   *  something to hand to anybody with a staff login. */
  seated: number;
  opened_at: string | null;
};

export const getTables = () => request<Table[]>("/api/tables");

/** The group has left: close the sitting and free the table.
 *
 *  ⚠️ CANCELS WHATEVER NOBODY PAID FOR, and the console says so before asking.
 *  A round left unpaid holds its portions until the hour-long payment window
 *  expires, which is stock withheld from the next table. */
/** A fresh terms acceptance link for a restaurant that already exists (§208).
 *
 *  ⚠️ **THE PLAINTEXT EXISTS FOR THIS ONE RESPONSE.** The token is stored as a
 *  hash, so it cannot be looked up later — which is why this MINTS a new link
 *  rather than reading the old one, and why the previous link stops working. */
export type TermsLink = { terms_url: string; expires_at: string };

export const resendTerms = (restaurantId: number) =>
  request<TermsLink>(`/api/admin/restaurants/${restaurantId}/terms`, {
    method: "POST",
  });

export const closeTable = (id: number) =>
  request<Table>(`/api/tables/${id}/close`, { method: "POST" });

/** What settling a table answers with. ⚠️ **NO PAYMENT LINK IN IT, AND THAT IS
 *  DELIBERATE** — the link goes to the diners over WhatsApp. A link on a console
 *  screen is one a staff member can tap, and a table's bill paid from behind the
 *  counter is a card payment nobody at the table authorised. */
export type Bill = {
  sitting_id: number;
  total_paise: number;
  /** Round codes, oldest first — what the itemised bill was built from. */
  rounds: string[];
  /** How many phones were sent the bill. All of them; first to pay settles. */
  told: number;
};

/** What a Redo answered with (README §209).
 *
 *  ⚠️ **COUNTS, NEVER NUMBERS** — staff need to know whether the form went out
 *  and which rule stopped it, not their diners' phone numbers echoed onto a
 *  console screen. And `sent: 0` is an ANSWER: a table whose diners last wrote
 *  two days ago cannot be messaged at all, which is Meta's 24-hour rule rather
 *  than a fault. */
export type Resent = {
  sent: number;
  /** Phones outside the 24-hour window. Never attempted. */
  outside_window: number;
  /** Conversations the owner is running by hand right now. */
  paused: number;
  failed: number;
};

/** Send this table its menu Flow again.
 *
 *  ⚠️ **IT DOES NOT TOUCH THE CART.** A "redo" that emptied the table's order
 *  would throw away a round somebody is part-way through ordering, which is not
 *  what the word means to whoever pressed it. */
export const redoTable = (id: number) =>
  request<Resent>(`/api/tables/${id}/redo`, { method: "POST" });

/** Bill this table for its whole visit (README §205).
 *
 *  ⚠️ **SETTLING IS NOT CLOSING.** Money and furniture are different decisions —
 *  a group that has paid for its mains may still order dessert — so this sends
 *  the bill and leaves the table open. `closeTable` refuses until the tab is
 *  paid, which is the only ordering between the two the server enforces. */
export const settleTable = (id: number) =>
  request<Bill>(`/api/tables/${id}/settle`, { method: "POST" });

export const createTable = (label: string) =>
  request<Table>("/api/tables", {
    method: "POST",
    body: JSON.stringify({ label }),
  });

export const updateTable = (
  id: number,
  patch: { label?: string; active?: boolean },
) =>
  request<Table>(`/api/tables/${id}`, {
    method: "PATCH",
    body: JSON.stringify(patch),
  });

export const deleteTable = (id: number) =>
  request<void>(`/api/tables/${id}`, { method: "DELETE" });

/** The QR image for one table, as a blob to point an `<img>` at.
 *
 *  ⚠️ **FETCHED WITH CREDENTIALS RATHER THAN PUT IN AN `<img src>`.** The route
 *  is tenant-scoped behind the session cookie, and a cross-origin `<img>` does
 *  not send one — the console runs on a different origin from the API in
 *  development and in production both. So the bytes come through `fetch` and
 *  become a blob URL, which also means the printed sheet shows an image that is
 *  definitely the one this signed-in owner is allowed to see.
 *
 *  Not cached by the server: the code is stable but the link points at the
 *  restaurant's WhatsApp number, so a number change must produce a new image.
 */
export async function fetchTableQr(id: number): Promise<Blob> {
  const response = await fetch(`${API_URL}/api/tables/${id}/qr.svg`, {
    credentials: "include",
  });
  if (!response.ok) {
    let body: unknown = null;
    try {
      body = await response.json();
    } catch {
      // A non-JSON refusal still has a status worth reporting.
    }
    throw new ApiError(messageFrom(body, response.status), response.status);
  }
  return response.blob();
}

export type SettlementSettings = Pick<AdminRestaurantDetail,
  "bank_ifsc" | "bank_account_holder" | "cashfree_vendor_id">;

export type SettlementInput = {
  bank_account_number?: string;
  bank_ifsc?: string;
  bank_account_holder?: string;
};

export const getSettlementSettings = () =>
  request<SettlementSettings>("/api/settlement");

export const setSettlementSettings = (body: SettlementInput) =>
  request<SettlementSettings>("/api/settlement", {
    method: "PATCH", body: JSON.stringify(body),
  });

/** The most a restaurant may charge PER KILOMETRE for its own delivery
 *  person: ₹10/km.
 *
 *  Mirrors `SELF_DELIVERY_PER_KM_CAP_PAISE` in `app/models/restaurant.py`,
 *  which is where the rule actually lives — the API rejects anything above it
 *  with a 422 regardless of what this console allows. Kept here so the input
 *  can stop the operator before a round trip, never as the authority.
 *
 *  ⚠️ IT BOUNDS A RATE, NOT A BILL. The old ₹30 was the most a diner could pay
 *  for delivery at all; this caps each kilometre, and `delivery_radius_km` is
 *  what bounds the total — which is why every screen that offers this input
 *  states the radius beside it.
 */
export const SELF_DELIVERY_PER_KM_CAP_PAISE = 1_000;

/** What a staff member may set. `slug` only on create; `is_demo` never. */
export type AdminRestaurantInput = {
  bank_account_number?: string;
  bank_ifsc?: string;
  bank_account_holder?: string;
  name?: string;
  slug?: string;
  /** ⚠️ `self_delivery` CANNOT BE SET FALSE — there is no courier to switch to
   *  (README §145) and the API refuses it. The rate is paise per KILOMETRE
   *  (§146), and omitting it leaves whatever is stored, including null. */
  self_delivery?: boolean;
  self_delivery_per_km_paise?: number;
  /** The diner pays the advertised `delivery_fee_paise` and the RESTAURANT
   *  absorbs whatever the courier actually charged. Still routes through a
   *  courier — that is what separates it from `self_delivery`. */
  flat_delivery_fee?: boolean;
  cuisine?: string | null;
  hours?: string | null;
  delivery_area?: string | null;
  delivery_fee_paise?: number;
  min_order_paise?: number;
  tax_rate?: number;
  prep_time_minutes?: number;
  acceptance_sla_minutes?: number;
  opens_at?: string | null;
  closes_at?: string | null;
  timezone?: string;
  accepts_orders?: boolean;
  max_concurrent_orders?: number;
  latitude?: number | null;
  longitude?: number | null;
  delivery_radius_km?: number | null;
  cover_image_url?: string | null;
  /** Up to five, http(s) only, de-duplicated and blank-stripped by the API.
   *  Send the whole list: it replaces what is stored rather than appending. */
  gallery_image_urls?: string[];
  gstin?: string | null;
  /** Ten characters, upper-cased by the API. Send it with `gstin` and the two
   *  are cross-checked; a mismatch is a 422 rather than two numbers on one
   *  tax invoice. */
  business_pan?: string | null;
  /** Declared, not computed — the owner answers it. Null until they have. */
  turnover_above_threshold?: boolean | null;
  legal_name?: string | null;
  registered_address?: string | null;
  whatsapp_phone?: string | null;
  owner_phone?: string | null;
  support_name?: string | null;
  support_email?: string | null;
  /** Sent even when empty: on PATCH an absent field means "leave it alone",
   *  so omitting an empty list would make clearing the last tag impossible. */
  tags?: string[];
};

/** A restaurant's own Pidge credentials, attached by a NOKVO rep.
 *
 *  ⚠️ POSTS TO THE ADMIN ROUTE, NOT `/api/delivery/partner`. That one is scoped
 *  by the caller's own `restaurant_id`, which a staff account does not have —
 *  a rep calling it gets a 409. */
export type PartnerConnectInput = {
  username: string;
  /** Write-only. Nothing the API returns ever contains it. */
  password: string;
  radius_km?: number | null;
  latitude?: number | null;
  longitude?: number | null;
  city?: string | null;
  state?: string | null;
  pincode?: string | null;
};

export const connectRestaurantPartner = (
  restaurantId: number,
  body: PartnerConnectInput,
) =>
  request<unknown>(
    `/api/admin/restaurants/${restaurantId}/delivery/partner`,
    { method: "PUT", body: JSON.stringify(body) },
  );

export type AdminListFilters = {
  q?: string;
  connection?: ConnectionStatus;
  includeDemo?: boolean;
};

export const listRestaurants = (filters: AdminListFilters = {}) => {
  const params = new URLSearchParams();
  if (filters.q) params.set("q", filters.q);
  if (filters.connection) params.set("connection", filters.connection);
  if (filters.includeDemo) params.set("include_demo", "true");
  const query = params.toString();
  return request<AdminRestaurantRow[]>(
    `/api/admin/restaurants${query ? `?${query}` : ""}`,
  );
};

export const getRestaurant = (restaurantId: number) =>
  request<AdminRestaurantDetail>(`/api/admin/restaurants/${restaurantId}`);

// ⚠️ THE OLD `createRestaurant` WAS DELETED HERE, NOT MOVED. It was a stale
// client for the plain-create route that went away when Embedded Signup landed
// — it had no callers, and it posted `AdminRestaurantInput` to
// `/api/admin/restaurants`. That URL is live again under §124 with a different
// body, so leaving it would have been worse than dead code: a plausible
// function pointing at a real endpoint that would 422 on every call. The
// replacement is further down, beside `connectWhatsApp`.

export const updateRestaurant = (
  restaurantId: number,
  body: AdminRestaurantInput,
) =>
  request<AdminRestaurantDetail>(`/api/admin/restaurants/${restaurantId}`, {
    method: "PATCH",
    body: JSON.stringify(body),
  });

/**
 * What a hard delete destroyed, counted before it happened.
 *
 * `deleted` and `orphaned` are keyed by table name rather than being fixed
 * fields, because the set of cascading tables is a property of the database
 * schema and not of this call — a table added there should widen the response
 * without needing a matching field here.
 */
export type RestaurantDeleted = {
  id: number;
  slug: string;
  name: string;
  deleted: Record<string, number>;
  orphaned: Record<string, number>;
};

/**
 * ⚠️ IRREVERSIBLE. Deletes the restaurant and everything cascading from it —
 * orders included, which is the revenue history analytics are derived from.
 *
 * `confirm` must be the restaurant's SLUG. The id is already in the URL, so
 * confirming with it would only prove the caller can copy a number they may
 * have mistyped in the first place. `force` overrides the server's refusal to
 * delete a restaurant with orders still in flight.
 */
export const deleteRestaurant = (
  restaurantId: number,
  confirm: string,
  force = false,
) =>
  request<RestaurantDeleted>(
    `/api/admin/restaurants/${restaurantId}` +
      `?confirm=${encodeURIComponent(confirm)}${force ? "&force=true" : ""}`,
    { method: "DELETE" },
  );

// ---------------------------------------------------------------- delivery runs
//
// ⚠️ THE ONLY UNAUTHENTICATED CALLS IN THIS FILE. A delivery rider has no
// console account and should not need one: they are handed a link on WhatsApp
// and they are standing next to a bike. The token in the path IS the
// credential — see `backend/app/api/self_delivery.py`.

/** Like `request`, without the session cookie.
 *
 *  ⚠️ `credentials: "omit"` IS THE POINT, not a saving. These pages are opened
 *  on a rider's or a diner's phone, which has no session and never will, and
 *  sending one anyway would suggest the endpoint reads it. It does not: a route
 *  that accepted either a token or a cookie would have two ways in and only one
 *  of them tested.
 */
async function publicRequest<T>(path: string, init?: RequestInit): Promise<T> {
  let response: Response;
  try {
    response = await fetch(`${API_URL}${path}`, {
      ...init,
      credentials: "omit",
      headers: { "Content-Type": "application/json", ...init?.headers },
    });
  } catch {
    throw new ApiError("Can't reach the server. Check your signal.", 0);
  }

  if (response.status === 204) return undefined as T;

  const body = await response.json().catch(() => null);
  if (!response.ok) {
    throw new ApiError(messageFrom(body, response.status), response.status);
  }
  return body as T;
}

export type RunStatus = "offered" | "started" | "delivered" | "cancelled";

/** The restaurant's OWN rider on an order, as the console board sees them.
 *
 *  ⚠️ NEVER SET AT THE SAME TIME AS `Order.delivery`. A self-delivery order
 *  writes no courier row at all — nobody is quoted, nobody is booked — so the
 *  two are different shapes for different worlds, not one field with a flag.
 *
 *  ⚠️ THE LINK IS NOT IN HERE. Only its HMAC is stored, so there is nothing to
 *  return: `mintRiderLink` issues a fresh one and hands it over exactly once. */
export type OrderRun = {
  status: RunStatus;
  partner_name: string | null;
  partner_phone: string | null;
  started_at: string | null;
  delivered_at: string | null;
  /** When Graph ACCEPTED the message — which is not the same as the rider
   *  having received it, and the two are kept apart deliberately. Null means
   *  nobody has been messaged yet. */
  notified_at: string | null;
  last_error: string | null;
};

export type RunItem = {
  name: string;
  qty: number;
  /** The names of what the diner chose. The rider is checking a bag, not
   *  pricing it, so the amounts are deliberately absent. */
  options: string[];
};

/** What the rider's page shows — and nothing else. `OrderOut` is deliberately
 *  not reused: it carries the SLA stamp, the cancellation attribution and the
 *  courier row, none of which is a rider's business. */
export type Run = {
  status: RunStatus;
  order_status: OrderStatus;
  code: string;
  restaurant_name: string;
  items: RunItem[];
  total_paise: number;
  delivery_paise: number;
  address: string | null;
  lat: number | null;
  lng: number | null;
  /** Built server-side, so the "coordinates when geocoded, typed address
   *  otherwise" rule lives next to the columns that decide it. Null when the
   *  order has neither. */
  directions_url: string | null;
  diner_phone: string;
  diner_name: string | null;
  expires_at: string;
};

export const getRun = (token: string) =>
  publicRequest<Run>(`/api/track/run/${encodeURIComponent(token)}`);

export const startRun = (token: string) =>
  publicRequest<Run>(`/api/track/run/${encodeURIComponent(token)}/start`, {
    method: "POST",
  });

export const deliverRun = (token: string) =>
  publicRequest<Run>(`/api/track/run/${encodeURIComponent(token)}/deliver`, {
    method: "POST",
  });

/** Where the rider is. 204 whether or not the position was kept — a fix too
 *  vague to be one is dropped server-side, and telling the page about it would
 *  only make a phone that is simply indoors retry harder. */
export const sendPing = (
  token: string,
  body: { lat: number; lng: number; accuracy?: number },
) =>
  publicRequest<void>(`/api/track/run/${encodeURIComponent(token)}/ping`, {
    method: "POST",
    body: JSON.stringify(body),
  });

/** The diner's own view of their order.
 *
 *  ⚠️ NARROWER THAN `Order`, AND THE OMISSIONS ARE THE DESIGN. The diner knows
 *  what they ordered; the value is entirely in the two things WhatsApp answers
 *  badly — where the food is, and where the rider is.
 *
 *  ⚠️ `rider_lat`/`rider_lng` ARE NULL EXCEPT WHILE THE TRIP IS LIVE. That is a
 *  server-side rule, not a rendering choice: a named worker's position is shown
 *  for the length of the delivery they agreed to and not a moment after. */
export type Tracking = {
  code: string;
  status: OrderStatus;
  /** The words, from the backend's `STATUS_LABELS`. Never render the enum —
   *  "out_for_delivery" on a phone is wire format, not English. */
  status_label: string;
  restaurant_name: string;
  total_paise: number;
  address: string | null;
  rider_lat: number | null;
  rider_lng: number | null;
  /** Straight-line, and named so — "is it close" is answered by either. */
  rider_km_away: number | null;
  /** Whoever is carrying it — the restaurant's own rider or a courier's. */
  rider_name: string | null;
  /** The courier's own live page. ⚠️ THE ONLY LIVE POSITION AN AGGREGATOR
   *  ORDER HAS: `rider_lat`/`rider_lng` are null for every one of them, and
   *  not because the trip ended — nothing stores a courier's coordinates. */
  courier_tracking_url: string | null;
  /** "Pidge", "Uber". Null unless there is a link to open or a rider to
   *  expect, so a dispatch nobody has accepted renders no card. */
  courier_label: string | null;
  /** When the position above was measured, ISO-8601. ⚠️ AS LOAD-BEARING AS THE
   *  COORDINATES: a dot drawn with no age on it looks equally confident about a
   *  four-second fix and a four-minute one. */
  rider_reported_at: string | null;
  /** What the handset claimed, in metres — drawn as the halo. */
  rider_accuracy_m: number | null;
  /** The last few minutes of the path, oldest first. Bounded server-side. */
  rider_trail: TrackPoint[];

  /** The door. Null for an address nobody geocoded, which is the ordinary case
   *  for an address a diner typed. */
  dest_lat: number | null;
  dest_lng: number | null;
  /** The kitchen. What makes the map legible before a rider exists. */
  origin_lat: number | null;
  origin_lng: number | null;

  /** Which piece of the world to draw on, or null when this order has no
   *  coordinates anywhere and therefore no map. */
  map: MapFrame | null;

  /** Only once the food arrived: a rating collected mid-cook rates the wait. */
  can_review: boolean;
  my_rating: number | null;
  my_comment: string | null;
};

export type TrackPoint = {
  lat: number;
  lng: number;
  /** ISO-8601. */
  at: string;
  accuracy_m: number | null;
};

/** The frame the basemap shows. Markers are placed on it in the browser with
 *  the projection in `lib/track/mercator.ts`, which must stay identical to
 *  `backend/app/self_delivery/mapframe.py`. */
export type MapFrame = {
  center_lat: number;
  center_lng: number;
  zoom: number;
  width: number;
  height: number;
  /** Identity of this exact frame — the basemap's cache key. */
  key: string;
};

/** How big a map the page has room for, in CSS pixels. Sent because the frame
 *  the server picks depends on it — a tall map fits a longer journey at the
 *  same zoom — and clamped server-side either way. */
export type MapSize = { width: number; height: number };

const sized = (size?: MapSize) =>
  size ? `?w=${Math.round(size.width)}&h=${Math.round(size.height)}` : "";

export const getTracking = (token: string, size?: MapSize) =>
  publicRequest<Tracking>(
    `/api/track/order/${encodeURIComponent(token)}${sized(size)}`,
  );

/** The live stream of the same object, for `EventSource`.
 *
 *  ⚠️ THE STREAM IS THE LIVE ANSWER; `getTracking` IS THE FIRST PAINT AND THE
 *  FALLBACK. Both exist on purpose — see `useTracking`, which draws from
 *  whichever is working. A page built only on the stream shows nothing at all
 *  on a network that strips `text/event-stream`, and some mobile proxies do. */
export const trackingStreamUrl = (token: string, size?: MapSize) =>
  `${API_URL}/api/track/order/${encodeURIComponent(token)}/stream${sized(size)}`;

export const leaveFeedback = (
  token: string,
  body: { rating: number; comment?: string },
) =>
  publicRequest<Tracking>(
    `/api/track/order/${encodeURIComponent(token)}/feedback`,
    { method: "POST", body: JSON.stringify(body) },
  );

/** How the tracking page should draw its map.
 *
 *  ⚠️ FETCHED AT RUNTIME RATHER THAN BAKED IN AS `NEXT_PUBLIC_*`. Next inlines
 *  those at BUILD time (`frontend/Dockerfile` says so in as many words), which
 *  would mean a Maps key that cannot be added, rotated or revoked without
 *  rebuilding and redeploying this image. It comes from the backend's
 *  environment like every other credential in the system.
 *
 *  ⚠️ AND IT IS A DIFFERENT KEY FROM THE ONE `trackingMapUrl` SPENDS. That one
 *  is server-side and IP-restricted and must never reach a browser; this one is
 *  public by construction — a Maps JavaScript key is fetched by every viewer of
 *  every page that draws a map — and is protected by an HTTP-referrer
 *  restriction instead. `backend/app/core/config.py` argues both. */
export type MapConfig = {
  /** Null when none is configured, in which case the page draws the
   *  server-proxied static basemap and the map cannot be panned. */
  browser_key: string | null;
};

export const getMapConfig = () =>
  publicRequest<MapConfig>("/api/track/map-config");

/** The basemap under the markers: streets, and nothing drawn on them.
 *
 *  ⚠️ SERVED BY OUR BACKEND, NOT BY GOOGLE DIRECTLY, and that is not a detour.
 *  The Maps key is a server-side credential — putting it in this bundle as a
 *  `NEXT_PUBLIC_*` value would publish it to every viewer of every tracking
 *  link.
 *
 *  ⚠️ AND THE URL IS DERIVED ENTIRELY FROM THE FRAME, WHICH IS THE POINT. The
 *  old one carried a cache-buster and was refetched on every poll, so the rider
 *  — who was drawn INTO the image — only moved when a new picture finished
 *  loading, after a visible flash. Now the frame changes every few hundred
 *  metres, the same URL is answered from cache in between, and the markers on
 *  top move continuously. */
export const trackingMapUrl = (
  token: string,
  frame: MapFrame,
  theme: "light" | "dark",
) =>
  `${API_URL}/api/track/order/${encodeURIComponent(token)}/map.png` +
  `?c=${frame.center_lat},${frame.center_lng}&z=${frame.zoom}` +
  `&s=${frame.width}x${frame.height}&theme=${theme}`;

/** A freshly minted rider link, returned to the console EXACTLY once.
 *
 *  ⚠️ ASKING AGAIN MINTS A DIFFERENT LINK AND KILLS THIS ONE. Only the HMAC is
 *  stored, so there is no "show it to me again" — and rotating is the intent:
 *  the button is pressed because the first message did not arrive.
 */
export type RiderLink = {
  url: string;
  partner_name: string | null;
  partner_phone: string | null;
  /** `wa.me` with the message already written, opened from the restaurant's own
   *  phone. No template, no 24-hour window, no Meta review — this is a human
   *  forwarding a link, which is what a kitchen does today anyway. */
  whatsapp_url: string | null;
  expires_at: string;
};

export const mintRiderLink = (orderId: number) =>
  request<RiderLink>(`/api/orders/${orderId}/rider-link`, { method: "POST" });

// -------------------------------------------------------------- taste analytics
//
// The restaurant's view of the knowledge graph: what their own diners want, and
// whether the menu carries it.
//
// ⚠️ CONCEPTS AND COUNTS ONLY. No diner, no order, no amount, no date somebody
// ate — the graph's whole defence is that only derived attributes ever move, and
// this hands data to a party with a direct interest in the individual. There is
// no field below capable of naming one.

export type TasteNodeType =
  | "cuisine"
  | "dish_concept"
  | "ingredient"
  | "attribute"
  | "diet"
  | "spice_level"
  | "allergen"
  | "price_band";

export type Concept = {
  key: string;
  label: string;
  node_type: TasteNodeType;
};

export type ConceptDemand = {
  concept: Concept;
  /** Distinct diners of THIS restaurant holding the concept.
   *
   *  ⚠️ ZERO WHEN `suppressed`, not the real number — the cohort floor holds on
   *  the server, so the true count is never in this page's source. */
  diners: number;
  avoiders: number;
  suppressed: boolean;
  last_seen: string | null;
};

/** Demand set against menu coverage. `dishes === 0` is the actionable case. */
export type ConceptGap = {
  concept: Concept;
  diners: number;
  dishes: number;
  suppressed: boolean;
};

export type DishCell = {
  concept: Concept;
  /** How strongly the DISH carries the concept. */
  weight: number;
  /** How many diners want it. */
  diners: number;
};

export type DishConcepts = {
  menu_item_id: number;
  name: string;
  cells: DishCell[];
};

export type TrendSeries = {
  concept: Concept;
  points: { week: string; diners: number }[];
};

export type TasteAnalytics = {
  /** `false` is a state to explain, not an error. */
  enabled: boolean;
  /** How many diners must stand behind a figure before it is shown. Sent so the
   *  page can explain a suppressed row rather than showing an unaccountable
   *  blank. */
  min_cohort: number;
  window_days: number;
  /** Which concepts the grid gets columns for, in order — chosen server-side
   *  by demand, so the grid shows what people want rather than whatever the
   *  mapper tags everything with. */
  grid: Concept[];
  gaps: ConceptGap[];
  demand: ConceptDemand[];
  dishes: DishConcepts[];
  emerging: TrendSeries[];
};

export const getTasteAnalytics = () =>
  request<TasteAnalytics>("/api/analytics/taste");

// ------------------------------------------------------------ customer support
//
// A diner reports a problem from the order tracker, and it lands here. An
// unanswered ticket costs the restaurant visibility in discovery, so these are
// not merely a mailbox — answering one is what lifts the penalty.

export type TicketStatus = "open" | "answered" | "closed";

export type Ticket = {
  id: number;
  order_code: string;
  diner_wa_id: string;
  diner_name: string | null;
  body: string;
  status: TicketStatus;
  /** Open for longer than the SLA. Computed server-side so the console, the
   *  ranking and the tests cannot disagree about when a ticket is late. */
  overdue: boolean;
  response: string | null;
  responded_by: string | null;
  answered_at: string | null;
  created_at: string;
};

export type TicketSummary = {
  open: number;
  overdue: number;
  /** What being behind currently costs in discovery. Shown to the restaurant,
   *  because a penalty they cannot see is one they cannot act on. */
  ranking_penalty: number;
};

export const getTickets = () => request<Ticket[]>("/api/support/tickets");

export const getTicketSummary = () =>
  request<TicketSummary>("/api/support/summary");

/** Reply to the diner. This is what clears the ranking penalty. */
export const respondToTicket = (ticketId: number, response: string) =>
  request<Ticket>(`/api/support/tickets/${ticketId}/respond`, {
    method: "POST",
    body: JSON.stringify({ response }),
  });

/** Handled another way — a phone call, a refund, nothing needed. Counts as
 *  handled without inventing a reply that would reach a real diner. */
export const closeTicket = (ticketId: number) =>
  request<Ticket>(`/api/support/tickets/${ticketId}/close`, { method: "POST" });

// --------------------------------------------------------- the delivery wallet
//
// Courier delivery is prepaid. A restaurant tops the wallet up, every booking
// is debited at what the courier actually charged, and going in-house is
// refused until the balance is spent.
//
// ⚠️ A NULL WALLET IS A REAL ANSWER AND MUST BE RENDERED AS ONE. A restaurant
// that was never put on the prepaid model has no wallet, and drawing it a
// balance of ₹0 would say it had run out of something it never had.

export const MIN_TOPUP_PAISE = 50_000;

/** Mirrors `LOW_BALANCE_PAISE` in `app/models/wallet.py`, which is where the
 *  rule lives. Kept here so the console can style a low balance without a
 *  round trip — never as the authority. */
export const LOW_BALANCE_PAISE = 15_000;

export type WalletEntryKind = "topup" | "debit" | "refund" | "adjustment";

export type WalletEntry = {
  id: number;
  kind: WalletEntryKind;
  /** Signed as stored — top-ups positive, debits negative. Render the sign
   *  from this rather than inferring it from `kind`, so the two can never be
   *  shown disagreeing. */
  amount_paise: number;
  balance_after_paise: number;
  delivery_id: number | null;
  note: string | null;
  created_at: string;
};

export type Wallet = {
  /** ⚠️ MAY BE NEGATIVE, by at most one delivery. The balance is checked
   *  against what the diner was shown and debited what the courier actually
   *  charged; when the second is higher the food is already on a bike. */
  balance_paise: number;
  low: boolean;
  low_balance_warned_at: string | null;
  entries: WalletEntry[];
};

/** This restaurant's wallet, or `null` when it is not on the prepaid model. */
export const getWallet = () => request<Wallet | null>("/api/wallet");

/** What the browser needs to open Razorpay Checkout.
 *
 *  ⚠️ THIS CREDITS NOTHING. It records an intent and returns an order id; the
 *  money arrives over Razorpay's webhook, which is the only thing that can
 *  prove it did. There is deliberately no "confirm my payment" call — a page
 *  cannot be trusted to say money moved. */
export type TopupIntent = {
  razorpay_order_id: string;
  /** Public by design: it identifies the merchant to the checkout script. */
  razorpay_key_id: string;
  amount_paise: number;
};

export const startTopup = (amount_paise: number) =>
  request<TopupIntent>("/api/wallet/topup", {
    method: "POST",
    body: JSON.stringify({ amount_paise }),
  });

/** Staff: one restaurant's wallet, or `null` when it has none.
 *
 *  Distinct from `getWallet` above, which answers for the signed-in
 *  restaurant's OWN wallet and cannot answer for somebody else's. */
export const getRestaurantWallet = (restaurantId: number) =>
  request<Wallet | null>(`/api/admin/restaurants/${restaurantId}/wallet`);

/** Staff: put a restaurant onto prepaid delivery. Idempotent. */
export const openWallet = (restaurantId: number) =>
  request<Wallet>(`/api/admin/restaurants/${restaurantId}/wallet`, {
    method: "POST",
  });

/** Staff: move a balance by hand, with a reason. NOT the top-up path. */
export const adjustWallet = (
  restaurantId: number,
  body: { amount_paise: number; note: string },
) =>
  request<Wallet>(`/api/admin/restaurants/${restaurantId}/wallet/adjust`, {
    method: "POST",
    body: JSON.stringify(body),
  });

// ------------------------------------------------------------------ places
//
// Google Places, proxied through our own backend (`app/api/places.py`) —
// never called from the browser directly, the same rule `trackingMapUrl`
// above states for the Maps key: it is a server-side credential, and a
// `NEXT_PUBLIC_*` copy would publish it to every viewer. Used from
// `RestaurantForm.tsx`, the restaurant self-service settings page, and the
// Pidge `ConnectForm` — three different "where is this?" fields, one lookup.

export type PlaceSuggestion = {
  place_id: string;
  title: string;
  subtitle: string;
};

export type PlaceDetails = {
  latitude: number;
  longitude: number;
  formatted_address: string;
  area: string | null;
  city: string | null;
  state: string | null;
  pincode: string | null;
};

export const autocompletePlaces = (
  input: string,
  sessionToken: string,
  bias?: { lat: number; lng: number },
) => {
  const params = new URLSearchParams({ input, session_token: sessionToken });
  if (bias) {
    params.set("lat", String(bias.lat));
    params.set("lng", String(bias.lng));
  }
  return request<{
    suggestions: PlaceSuggestion[];
    /** False when the LOOKUP failed — a key restricted to the wrong IP, the
     *  wrong API enabled, a quota, a timeout. `true` with an empty list is a
     *  real answer: Google looked and knows of no such place. The two must not
     *  render the same, or a refused key looks like a plain text box. */
    available: boolean;
  }>(
    `/api/places/autocomplete?${params}`,
  );
};

export const placeDetails = (placeId: string, sessionToken: string) =>
  request<PlaceDetails>(
    `/api/places/details?${new URLSearchParams({
      place_id: placeId,
      session_token: sessionToken,
    })}`,
  );

// ------------------------------------------------------- delivery settings
//
// Who delivers (own rider vs. Pidge) and, if it is Pidge, the account that
// books it. Owner-writable — `PATCH /api/delivery/mode` mirrors the same two
// rules `updateRestaurant`'s self-delivery fields are checked against on the
// server, so a switch that would be refused there is shown disabled here
// rather than failing after the click.
//
// ⚠️ NOT `delivery_wallets` ABOVE. `PartnerOut.balance_paise` is a balance on
// the restaurant's OWN Pidge account — NOKVO never holds this money, and
// usually cannot even read the balance (see the field's own comment). The
// `Wallet` type above is the unrelated, NOKVO-custodied prepaid ledger.

export type DeliveryPartnerAccount = {
  provider: "pidge";
  connected: boolean;
  /** e.g. "••••4f2a" — the LAST four characters, so it identifies the key to
   *  whoever pasted it and is worth nothing to anyone else. */
  credential_masked: string | null;
  enabled: boolean;
  verified_at: string | null;
  last_error: string | null;
  coverage: {
    radius_km?: number;
    latitude?: number;
    longitude?: number;
    city?: string;
    state?: string;
    pincode?: string;
  };
  circuit_open_until: string | null;
  funds_exhausted_at: string | null;
  funds_warned_at: string | null;
  /** ⚠️ `null` MEANS "WE CANNOT SEE IT", NEVER ZERO. It is populated only
   *  when the backend has a configured Pidge balance endpoint; render "your
   *  balance lives on Pidge" for `null`, never a ₹0. */
  balance_paise: number | null;
  balance_checked_at: string | null;
  topup_url: string | null;
  /** THIS restaurant's own courier callback URL, to paste into its own Pidge
   *  account so status updates arrive in seconds instead of on our next poll.
   *
   *  ⚠️ IT IS A SECRET, AND IT IS THEIRS — one account's, never the platform's.
   *  Show it behind a copy button, never in a screenshot-friendly block of
   *  page furniture, and do not log it. `null` means no token has been minted
   *  yet (or the deployment has no public base URL), in which case render the
   *  "generate" action rather than an empty field. */
  callback_url: string | null;
};

export type DeliveryWalletHold = {
  balance_paise: number;
  message: string;
};

export type DeliverySettings = {
  /** Pidge's own dashboard — where an owner fetches their API key and tops the
   *  wallet up. Present whether or not an account is connected, because
   *  getting the key means going there first. */
  topup_url: string | null;
  self_delivery: boolean;
  /** Paise per KILOMETRE (README §146), not per delivery. Read beside
   *  `delivery_radius_km`, which is what bounds what a diner actually pays. */
  self_delivery_per_km_paise: number | null;
  partner: DeliveryPartnerAccount | null;
  /** Present only while switching to in-house would be refused — `null` is
   *  "nothing is stopping you", not "unknown". */
  wallet_hold: DeliveryWalletHold | null;
  /** The restaurant's own dropoff point, set through `setDeliveryLocation`.
   *  Both null together, or both set — never one alone (the API refuses
   *  that combination). Feeds the WhatsApp ordering "too far to deliver"
   *  check, alongside `delivery_radius_km`. */
  latitude: number | null;
  longitude: number | null;
  delivery_radius_km: number | null;
  /** Where a courier is sent to collect. Read back so the console can show an
   *  address a human can check, rather than a pair of coordinates. */
  pickup_address: string | null;
  city: string | null;
  state: string | null;
  postal_code: string | null;
  /** How long this kitchen says it needs, and how long an order may sit at
   *  `new` before `app/orders/sla.py` cancels it on its own.
   *
   *  ⚠️ **THE ORDER BOARD READS THESE RATHER THAN ASSUMING THEM.** It shows a
   *  new order's clock escalating toward the minute it will be swept, and the
   *  sweeper's timeout is per restaurant on purpose: "One global constant would
   *  impose a service level on kitchens that never agreed to it." A countdown
   *  computed from an assumed 20 minutes would be false on screen for every
   *  kitchen set to anything else — see `lib/console/urgency.ts`. */
  prep_time_minutes: number;
  acceptance_sla_minutes: number;
};

/** One of the restaurant's own riders.
 *
 *  ⚠️ "RIDER" HERE, `DeliveryPartner` IN THE DATABASE, and neither of them is
 *  `DeliveryPartnerAccount` above — that one is the Pidge LOGIN, with a wallet
 *  attached. A person and a billing account should not share a noun on the
 *  same screen. */
export type Rider = {
  id: number;
  name: string;
  /** E.164 digits, no '+'. The server completes a bare ten-digit number, so
   *  what comes back is often longer than what was typed. */
  phone: string;
  /** Deactivated riders are still listed — that is what makes "bring them
   *  back" offerable, and a rider who is off this week is not the same fact
   *  as one who never existed. */
  active: boolean;
  created_at: string;
};

export const listRiders = () => request<Rider[]>("/api/delivery/riders");

export const addRider = (body: { name: string; phone: string }) =>
  request<Rider>("/api/delivery/riders", {
    method: "POST",
    body: JSON.stringify(body),
  });

export const updateRider = (
  id: number,
  body: { name?: string; phone?: string; active?: boolean },
) =>
  request<Rider>(`/api/delivery/riders/${id}`, {
    method: "PATCH",
    body: JSON.stringify(body),
  });

/** ⚠️ DEACTIVATES; NEVER DELETES. `delivery_runs.partner_id` is SET NULL, so a
 *  real delete would anonymise every delivery this person ever made — and "who
 *  carried this order" is the question asked when one goes wrong. */
export const removeRider = (id: number) =>
  request<Rider>(`/api/delivery/riders/${id}`, { method: "DELETE" });

export const getDeliverySettings = () =>
  request<DeliverySettings>("/api/delivery");

export const setDeliveryMode = (body: {
  self_delivery: boolean;
  self_delivery_per_km_paise?: number;
}) =>
  request<DeliverySettings>("/api/delivery/mode", {
    method: "PATCH",
    body: JSON.stringify(body),
  });

/** Where deliveries are measured from. Every field is omit-to-leave-unchanged,
 *  unlike `setDeliveryMode`, which is the switch itself and always sends the
 *  full state — this is a general settings PATCH. */
export const setDeliveryLocation = (body: {
  latitude?: number;
  longitude?: number;
  delivery_radius_km?: number;
  /** The same place picker yields these alongside the coordinates. Send them
   *  together — they describe one place, and a courier's create-order refuses
   *  to book without the city, state and pincode. */
  pickup_address?: string;
  city?: string;
  state?: string;
  postal_code?: string;
}) =>
  request<DeliverySettings>("/api/delivery/location", {
    method: "PATCH",
    body: JSON.stringify(body),
  });

/** Connect, or replace, this restaurant's own Pidge account.
 *
 *  ⚠️ `password` NEVER COMES BACK. Nothing this call — or any other in this
 *  section — returns contains it; the server proves the pair against Pidge's
 *  own API before storing anything.
 *
 *  ⚠️ A USERNAME AND A PASSWORD, NOT A SINGLE KEY. Pidge authenticates by
 *  `POST /login {username, password} -> {data: {token}}`; a single key was
 *  asked for here for a while on an unmeasured assumption, and this form then
 *  disagreed with the staff one — which still sent the pair — so one of the
 *  two connect paths was a 422. */
export const connectDeliveryPartner = (body: {
  username: string;
  password: string;
  radius_km?: number;
  latitude?: number;
  longitude?: number;
  city?: string;
  state?: string;
  pincode?: string;
}) =>
  request<DeliverySettings>("/api/delivery/partner", {
    method: "PUT",
    body: JSON.stringify(body),
  });

export const setDeliveryPartnerEnabled = (enabled: boolean) =>
  request<DeliverySettings>("/api/delivery/partner", {
    method: "PATCH",
    body: JSON.stringify({ enabled }),
  });

export const disconnectDeliveryPartner = () =>
  request<DeliverySettings>("/api/delivery/partner", { method: "DELETE" });

/** The "I've topped up" button: re-proves the stored credentials and, on a
 *  pass, ends a funds hold immediately rather than making the restaurant
 *  wait out the dispatcher's own retry cooldown. */
export const probeDeliveryPartner = () =>
  request<DeliverySettings>("/api/delivery/partner/probe", { method: "POST" });

/** Mint a fresh callback URL for this restaurant's courier account.
 *
 *  ⚠️ THE OLD URL DIES IMMEDIATELY AND PIDGE STILL HOLDS IT, so updates stop
 *  arriving until the new one is registered with them. Confirm before calling
 *  it: this is the revoke button, not a refresh. */
export const regenerateDeliveryCallback = () =>
  request<DeliverySettings>("/api/delivery/partner/callback", { method: "POST" });

/** One rider a self-delivery restaurant sends orders to.
 *
 *  ⚠️ `active: false` is a rider taken off the roster, NOT a deleted one. A
 *  delivery run names the partner who took it, so the row survives — "who
 *  carried order ND4K2P9" is the question asked when something went wrong with
 *  it. The list returns inactive riders precisely so the console can offer to
 *  bring one back.
 */
export type DeliveryPartner = {
  id: number;
  name: string;
  /** E.164 digits, no '+'. Normalised by the server: a bare ten-digit number is
   *  completed rather than refused, because the person typing it is standing in
   *  a restaurant. */
  phone: string;
  active: boolean;
  created_at: string;
};

export const getPartners = (restaurantId: number) =>
  request<DeliveryPartner[]>(`/api/admin/restaurants/${restaurantId}/partners`);

/** Registering a number that belongs to a DEACTIVATED rider brings them back
 *  and returns the same `id`. Only an already-active duplicate is a 409. */
export const addPartner = (
  restaurantId: number,
  body: { name: string; phone: string },
) =>
  request<DeliveryPartner>(`/api/admin/restaurants/${restaurantId}/partners`, {
    method: "POST",
    body: JSON.stringify(body),
  });

export const updatePartner = (
  restaurantId: number,
  partnerId: number,
  body: { name?: string; phone?: string; active?: boolean },
) =>
  request<DeliveryPartner>(
    `/api/admin/restaurants/${restaurantId}/partners/${partnerId}`,
    { method: "PATCH", body: JSON.stringify(body) },
  );

/** Takes a rider off the roster. DEACTIVATES — the row and its delivery history
 *  survive, which is why this returns the partner rather than 204. */
export const removePartner = (restaurantId: number, partnerId: number) =>
  request<DeliveryPartner>(
    `/api/admin/restaurants/${restaurantId}/partners/${partnerId}`,
    { method: "DELETE" },
  );

/** What the console needs to open Meta's popup. Served, not baked into the
 *  build — the test app and the production app are different ids. */
export type SignupConfig = {
  app_id: string;
  config_id: string;
  graph_version: string;
  ready: boolean;
};

export const getSignupConfig = () =>
  request<SignupConfig>("/api/admin/signup-config");

/** The code Meta's popup hands back, plus the restaurant to create with it.
 *  `waba_id` and `phone_number_id` are HINTS — the server derives the real
 *  values from the token and only cross-checks these. */
/** Everything about a restaurant EXCEPT its WhatsApp connection.
 *
 *  ⚠️ ONBOARDING IS TWO CALLS NOW (§124). Payment is a hard gate before Meta's
 *  popup, so the restaurant is created first — shut, with a plan it has not
 *  paid for — then paid for, then connected. `code` is deliberately absent
 *  here; it belongs to `connectWhatsApp`.
 */
export type CreateRestaurantInput = {
  restaurant: AdminRestaurantInput & { name: string };
  /** One of `PLANS`. Required on a sale — a restaurant nobody agreed a price
   *  with is a gap that only surfaces when somebody tries to bill it.
   *
   *  ⚠️ **AND IT MUST BE ABSENT ON A TRIAL (§215), WHICH IS WHY IT IS
   *  OPTIONAL HERE.** `RestaurantCreateIn` returns a 422 for a trial that
   *  names a plan or a price: a trial is sold with neither, and both are agreed
   *  when it converts through `subscriptionCheckout`. Sending `null` or a
   *  placeholder is not the same thing and is refused too. */
  plan_code?: string;
  /** What the rep agreed this restaurant pays each month, in paise. Between
   *  `MIN_MONTHLY_PAISE` and `MONTHLY_PAISE`.
   *
   *  ⚠️ OMITTED MEANS THE LIST PRICE, which is what every restaurant signed up
   *  for before a rep could agree anything else. The wizard always sends it —
   *  it makes somebody answer — but the API does not refuse a caller with no
   *  opinion about a price. It DOES refuse a number outside the range. */
  monthly_paise?: number;
  business_type: BusinessType;
  /** Start a free trial instead of collecting a first payment. It runs to a
   *  FIXED SHARED DATE (1 January 2027), not for a per-restaurant duration,
   *
   *  ⚠️ **A TRIAL IS SOLD WITH NO PLAN AND NO PRICE (§215), AND THE API
   *  REFUSES BOTH.** This used to require `plan_code` on the grounds that it
   *  recorded what the rep sold — an argument §214 showed was hollow, because
   *  `start_trial` overwrote the column seconds later and nothing put it back.
   *  The trial grants the 1-month plan's features; the real plan is agreed at
   *  conversion. */
  free_trial?: boolean;
  /** Signed handles from `stageDocument`. Required business documents depend on
   *  `business_type`; GSTIN is accepted and optional. */
  documents: string[];
};

export type CreatedRestaurant = {
  settlement_warning: string | null;
  restaurant: AdminRestaurantDetail;
  /** The link the OWNER opens on their OWN phone. The rep shows it; they do
   *  not click it.
   *
   *  ⚠️ THIS IS THE ONLY MOMENT IT EXISTS. The server stores only a hash, so a
   *  caller that drops it cannot ask for it again — it has to be re-minted,
   *  which invalidates the one already read out. */
  terms_url: string | null;
  plan_code: string;
  monthly_paise: number;
  term_months: number;
};

export const createRestaurant = (body: CreateRestaurantInput) =>
  request<CreatedRestaurant>("/api/admin/restaurants", {
    method: "POST",
    body: JSON.stringify(body),
  });

/** What became of the owner's console account, created when the WABA is linked.
 *
 *  `can_sign_in` is the only thing to branch on — the outcome strings exist so
 *  a rep can be told WHY when the answer is no, not so the UI can re-derive
 *  the answer from them. */
export type OwnerAccount = {
  outcome:
    | "created"
    | "attached"
    | "already"
    | "runs_another"
    | "is_staff"
    | "no_user";
  can_sign_in: boolean;
  name: string | null;
};

export type ConnectInput = {
  code: string;
  waba_id?: string;
  phone_number_id?: string;
};

export type ConnectResult = {
  restaurant: AdminRestaurantDetail;
  whatsapp: WhatsAppConnection;
  owner: OwnerAccount;
};

/**
 * ⚠️ REFUSES WITH 409 UNTIL THE RESTAURANT IS ENTITLED TO TRADE. The wizard's
 * own gate is a convenience; this is the one that holds.
 *
 * ⚠️ **"ENTITLED", NOT "PAID", SINCE §216 — a trial counts.** The gate asked
 * `golive.paid`, which is False for a trial by design, so the last step of
 * every trial onboarding was refused after the rep had already completed Meta's
 * popup and spent its single-use code.
 *
 * ⚠️ AND IT IS CALLED FROM TWO PLACES NOW. The onboarding wizard's connect
 * step, and `WhatsAppCard` on an existing restaurant that has no connection at
 * all — the state an abandoned or refused popup leaves behind, which used to be
 * a dead end.
 */
export const connectWhatsApp = (restaurantId: number, body: ConnectInput) =>
  request<ConnectResult>(
    `/api/admin/restaurants/${restaurantId}/whatsapp/connect`,
    { method: "POST", body: JSON.stringify(body) },
  );


// ----------------------------------------------------- parked onboardings
//
// ⚠️ **A DRAFT IS NOT A RESTAURANT.** §124 put the first server-side write on
// the wizard's pay step and these do not move it: a parked draft holds no slug,
// takes no name, has no subscription and cannot trade. What they remove is the
// browser's monopoly on the twenty minutes before that — see §217.

/** A parked onboarding, as the drafts list shows it. No payload: that is the
 *  whole form state per row, and a list of names does not need a dozen
 *  half-filled forms. */
export type OnboardingDraftSummary = {
  id: number;
  /** The restaurant name as typed, purely so the list is readable. Not a slug
   *  and not unique — two reps may both have a half-finished "Paradise
   *  Biryani", and neither has reserved anything. */
  name: string;
  step: string;
  updated_at: string;
  /** Whose visit this was. Drafts are not filtered to the caller: a draft a
   *  colleague started is one a superadmin may finish. */
  created_by_user_id: number;
};

export type OnboardingDraftDetail = OnboardingDraftSummary & {
  /** The wizard's own `Saved` shape, opaque to the server. ⚠️ NEVER TRUSTED AS
   *  A SHAPE — `onboarding/persist.ts:fromPayload` completes it against
   *  `EMPTY_DRAFT` and drops what is no longer valid, exactly as it does for a
   *  sessionStorage draft written by an older build. */
  payload: Record<string, unknown>;
};

export const listOnboardingDrafts = () =>
  request<OnboardingDraftSummary[]>("/api/admin/onboarding-drafts");

export const getOnboardingDraft = (draftId: number) =>
  request<OnboardingDraftDetail>(`/api/admin/onboarding-drafts/${draftId}`);

/** Park an onboarding, or overwrite the one already parked.
 *
 *  ⚠️ PASS `id` TO UPDATE. One route does both, because a rep who saves, keeps
 *  typing and saves again means "update the thing I parked" — and omitting the
 *  id would leave four drafts of one restaurant with no way to tell which is
 *  current. A 404 means a colleague deleted it; save without an id to keep the
 *  work.
 *
 *  ⚠️ BANK DETAILS ARE STRIPPED BOTH ENDS. The caller should not send them and
 *  the server removes them anyway. */
export const saveOnboardingDraft = (body: {
  id?: number;
  name: string;
  step: string;
  payload: Record<string, unknown>;
}) =>
  request<OnboardingDraftSummary>("/api/admin/onboarding-drafts", {
    method: "POST",
    body: JSON.stringify(body),
  });

/** ⚠️ IDEMPOTENT: a draft already gone is a success. The wizard deletes the
 *  draft it resumed from once the restaurant exists, and that must not fail the
 *  visit because a colleague tidied up first. */
export const deleteOnboardingDraft = (draftId: number) =>
  request<void>(`/api/admin/onboarding-drafts/${draftId}`, { method: "DELETE" });

// ------------------------------------------------------------- subscriptions

/** Signed PayU checkout fields; submit every returned field unchanged. */
export type PayUCheckout = { action: string; fields: Record<string, string> };

/** Cashfree's short-lived subscription session. */
export type CashfreeCheckout = {
  subscription_id: string;
  session_id: string;
  mode: string;
};

export type SubscriptionCheckout = PayUCheckout | CashfreeCheckout;

/**
 * Which gateway minted this checkout — decided BY VALUE, never by key presence.
 *
 * ⚠️ **`"action" in checkout` IS WHAT MADE CASHFREE UNREACHABLE.** One pydantic
 * model covers both gateways, so a Cashfree checkout arrived as
 * `{"action": null, "fields": null, "session_id": "…"}` — every key present, two
 * of them null. `in` is true for a key holding null, so EVERY Cashfree checkout
 * took the PayU branch and died in `Object.entries(null)` before the session id
 * was ever read. Three commits then “fixed” a branch nothing reached.
 *
 * The route now drops its nulls and this reads the values anyway, so neither
 * side alone can bring the fault back.
 */
export function isPayUCheckout(
  checkout: SubscriptionCheckout,
): checkout is PayUCheckout {
  const maybe = checkout as Partial<PayUCheckout>;
  return typeof maybe.action === "string" && !!maybe.action && !!maybe.fields;
}

/**
 * Register the mandate and collect month one.
 *
 * ⚠️ **`agreed` IS FOR A CONVERTING TRIAL AND NOTHING ELSE (§215).** A trial is
 * created with no plan and no price, so its row carries a `monthly_paise` of 0
 * — a figure outside the legal range, which is what makes it unmistakable for
 * a deal — and the server refuses to build a mandate from it. Passing the plan
 * and price here is what turns that row into a sale.
 *
 * ⚠️ AND IT IS REFUSED ON A ROW THAT ALREADY HAS A PRICE, with a 409. The
 * amount is frozen onto a mandate the bank honours for the whole term, so
 * re-pricing through this route would be a change nobody could see. The
 * onboarding pay step still calls this with no argument at all.
 */
export const startCheckout = (
  restaurantId: number,
  agreed?: { plan_code: string; monthly_paise: number },
) =>
  request<SubscriptionCheckout>(
    `/api/admin/restaurants/${restaurantId}/subscription/checkout`,
    agreed
      ? { method: "POST", body: JSON.stringify(agreed) }
      : { method: "POST" },
  );

export type SubscriptionView = {
  /** The server's spelling of the name. ⚠️ The cancel dialog compares what
   *  the owner types against THIS, never against a name assembled from
   *  another endpoint — a confirmation checked against the wrong string is
   *  a guard that either never passes or never guards. */
  restaurant_name: string;
  plan_code: string;
  plan_label: string;
  status:
    | "pending_mandate"
    /** The 1-month plan's features (§214) until 1 January 2027, paid for by nobody,
     *  with no plan or price agreed at all (§215). Serves
     *  like `active`; reverts to `pending_mandate` when the window closes. */
    | "trialing"
    | "active"
    | "past_due"
    | "cancelled"
    | "halted";
  term_months: number;
  charges_collected: number;
  monthly_paise: number;
  last_charge_at: string | null;
  last_charge_paise: number | null;
  next_debit_on: string | null;
  term_ends_at: string | null;
  mandate_instrument: string | null;
  /** What is still stopping the kitchen opening, in words a rep can act on.
   *  Null when nothing is. */
  blocking: string | null;
  /** Whole days left on a free trial, rounded up, null once it has closed.
   *  ⚠️ NO MANDATE IS TAKEN FOR A TRIAL, so chasing this number is the only
   *  thing that converts one. */
  trial_days_left: number | null;
  trial_ends_at: string | null;
  /** Set once the owner has cancelled AND settled the balance. Null means no
   *  cancellation is pending. */
  cancel_requested_at: string | null;
  /** The date service stops — always the current term's end, never sooner. */
  cancel_effective_on: string | null;
  /** When the term actually ended and the kitchen shut. The 30-day deletion
   *  clock runs from here, NOT from `cancel_requested_at`. */
  ended_at: string | null;
  /** What settling the rest of the term would cost TODAY. Quoted live by the
   *  server because it shrinks as the term runs down — never cache it. */
  cancel_balance_paise: number;
};

export const getSubscription = (restaurantId: number) =>
  request<SubscriptionView>(
    `/api/admin/restaurants/${restaurantId}/subscription`,
  );

// ------------------------------------------- the owner's own plan (README §182)
//
// ⚠️ NO `restaurantId` ARGUMENT, UNLIKE THE STAFF HELPER DIRECTLY ABOVE. These
// are merchant routes: the tenant comes from the session cookie, and the
// backend refuses to mount a route outside `/api/admin` that accepts a
// restaurant id at all. Adding one here would not be a shortcut, it would be a
// call that 404s.

export const getMyPlan = () => request<SubscriptionView>("/api/subscription");

/** What the browser still has to do, if anything. */
export type CancelStarted = {
  /** True only when there was nothing left to pay — the plan is already set to
   *  end and there is no checkout to open. */
  done: boolean;
  balance_paise: number;
  order_id: string | null;
  session_id: string | null;
  mode: string | null;
  subscription: SubscriptionView;
};

/** Ask to leave. ⚠️ THIS CANCELS NOTHING ON ITS OWN — unless `done` comes back
 *  true, the plan ends only after the returned checkout is paid. */
export const cancelMyPlan = (reason?: string) =>
  request<CancelStarted>("/api/subscription/cancel", {
    method: "POST",
    body: JSON.stringify({ reason: reason ?? null }),
  });

/** Change their mind, any time before the data is purged. ⚠️ Does NOT restore
 *  the mandate — Cashfree has no un-cancel, so collecting again needs a new
 *  one. */
export const reactivateMyPlan = () =>
  request<SubscriptionView>("/api/subscription/reactivate", { method: "POST" });

// ------------------------------------------------------- menu PDF import

/** One dish a machine proposed. Not a menu item until somebody accepts it. */
export type ImportItem = {
  id: number;
  category_title: string;
  name: string;
  description: string | null;
  /** NULL means the extractor could not read a price. Render an empty field
   *  the reviewer must fill — never a zero, which is a real price. */
  price_paise: number | null;
  veg: boolean;
  spice: string | null;
  page: number;
  /** The line this was read from — the reviewer's evidence, and all that
   *  remains of the PDF once extraction finishes. */
  source_text: string | null;
  decision: "pending" | "accepted" | "rejected";
  sort_order: number;
};

export type MenuImport = {
  id: number;
  status: "uploaded" | "extracting" | "ready" | "published" | "failed";
  filename: string;
  page_count: number;
  last_error: string | null;
  created_at: string;
  published_at: string | null;
  items: ImportItem[];
};

export type PublishResult = {
  categories_created: number;
  items_created: number;
};

/**
 * The same six calls against either family of routes.
 *
 * A merchant reaches them at `/api/menu/imports`, with the restaurant derived
 * from their session; a NOKVO rep at
 * `/api/admin/restaurants/{id}/menu-imports`, with it in the path. The backend
 * keeps those apart deliberately (`app/core/admin.py`), so the base path is
 * the one thing this takes as an argument rather than guessing from a role.
 */
export function menuImports(base: string) {
  return {
    upload(file: File) {
      const form = new FormData();
      form.append("file", file);
      return request<MenuImport>(base, { method: "POST", body: form });
    },
    get: (id: number) => request<MenuImport>(`${base}/${id}`),
    updateItem: (id: number, itemId: number, patch: Partial<ImportItem>) =>
      request<MenuImport>(`${base}/${id}/items/${itemId}`, {
        method: "PATCH",
        body: JSON.stringify(patch),
      }),
    decideAll: (id: number, decision: string, onlyPriced = false) =>
      request<MenuImport>(`${base}/${id}/decide-all`, {
        method: "POST",
        body: JSON.stringify({ decision, only_priced: onlyPriced }),
      }),
    publish: (id: number) =>
      request<PublishResult>(`${base}/${id}/publish`, { method: "POST" }),
    discard: (id: number) =>
      request<void>(`${base}/${id}`, { method: "DELETE" }),
  };
}

/** The merchant's own console. */
export const MERCHANT_IMPORTS = "/api/menu/imports";

/** A rep acting on a restaurant they are standing in. */
export const staffImports = (restaurantId: number) =>
  `/api/admin/restaurants/${restaurantId}/menu-imports`;

/* ------------------------------------------------------ a menu, pasted as JSON

   A second way in, beside the PDF import above, and a deliberately blunter
   one: no extraction, no review queue, no polling. Somebody has the menu as
   JSON already — from a POS export, a spreadsheet, or an AI that read the
   menu card — and wants it on the board.
*/

export type MenuJSONSkipped = {
  name: string;
  reason: string;
};

export type MenuJSONResult = {
  added: number;
  skipped: number;
  categories_created: number;
  skipped_items: MenuJSONSkipped[];
  /** Whether the taste graph was rebuilt after the import. */
  taste_mapped: boolean;
};

/**
 * Send a pasted menu.
 *
 * The body is passed through as parsed, NOT re-serialised field by field: the
 * backend owns what a menu item may contain, and a whitelist here would be a
 * second opinion that goes stale the first time a column is added.
 */
export const importMenuJSON = (base: string, payload: unknown) =>
  request<MenuJSONResult>(base, {
    method: "POST",
    body: JSON.stringify(payload),
  });

/** The merchant's own console. */
export const MERCHANT_MENU_JSON = "/api/menu/import-json";

/** A rep filling a menu during onboarding. */
export const staffMenuJSON = (restaurantId: number) =>
  `/api/admin/restaurants/${restaurantId}/menu-json`;

export const getRestaurantConnection = (restaurantId: number) =>
  request<WhatsAppConnection>(
    `/api/admin/restaurants/${restaurantId}/whatsapp`,
  );

export const retryWhatsApp = (restaurantId: number) =>
  request<WhatsAppConnection>(
    `/api/admin/restaurants/${restaurantId}/whatsapp/retry`,
    { method: "POST" },
  );

export const disconnectRestaurantWhatsApp = (restaurantId: number) =>
  request<WhatsAppConnection>(
    `/api/admin/restaurants/${restaurantId}/whatsapp`,
    { method: "DELETE" },
  );


// ------------------------------------------------------------- ultra admin
//
// ⚠️ EVERY CALL HERE IS REFUSED FOR A SUPERADMIN. `isUltraAdmin` decides what
// to draw; the server decides what is allowed, and `/api/ultra/*` sits behind a
// router-level dependency that admits only the higher tier.

export type Staff = {
  id: number;
  name: string;
  role: Role;
  created_at: string;
  mfa_enrolled: boolean;
  mfa_grace_ends_at: string | null;
  recovery_codes_left: number;
  facebook_linked: boolean;
  /** README §74/§76. Whether they have signed in with Google at least once. */
  google_bound: boolean;
  /** The address they were provisioned with, whether or not they have
   *  signed in yet. `null` for an account predating this. */
  google_email: string | null;
};

export type CreatedStaff = {
  staff: Staff;
  /** README §74/§76. No password anywhere — Google IS the credential,
   *  provisioned by the email sent to `createStaff`. */
  mfa_grace_ends_at: string;
};

/** README §76. What the console form validates a typed address against,
 *  before it ever reaches the server. */
export type UltraConfig = {
  staff_email_domains: string[];
};

export type Tenant = {
  id: number;
  slug: string;
  name: string;
  accepts_orders: boolean;
  plan_code: string | null;
  subscription_status: string | null;
  charges_collected: number;
  documents_verified: boolean;
  terms_accepted: boolean;
  orders_30d: number;
};

/** Meta's four billing categories, in the order the console shows them. */
export const MESSAGE_CATEGORIES = [
  "service",
  "marketing",
  "utility",
  "authentication",
] as const;

export type MessageCategory = (typeof MESSAGE_CATEGORIES)[number];

export type CategoryTotal = {
  category: MessageCategory;
  messages: number;
  /** ⚠️ NOT DERIVABLE FROM `messages`. Service conversations are free and free
   *  entry points exist, so "sent" and "paid for" are different numbers — which
   *  is what makes the tab reconcilable against a WhatsApp invoice. */
  billable: number;
  failed: number;
};

export type DailyTotal = {
  day: string;
  service: number;
  marketing: number;
  utility: number;
  authentication: number;
  unknown: number;
};

export type TenantMessages = {
  /** Null for the platform number, which belongs to no tenant by definition —
   *  mostly sign-in codes, and NOKVO's own spend. */
  restaurant_id: number | null;
  name: string;
  slug: string | null;
  service: number;
  marketing: number;
  utility: number;
  authentication: number;
  unknown: number;
  total: number;
  billable: number;
};

export type MessageUsage = {
  days: number;
  since: string;
  total: number;
  billable: number;
  totals: CategoryTotal[];
  daily: DailyTotal[];
  by_restaurant: TenantMessages[];
  /** Messages whose delivery status carried no pricing block. A number that
   *  climbs here means the tracker is going blind, so it is shown rather
   *  than folded into a total. */
  unclassified: number;
};

export type VoiceReason = { reason: string; count: number };

export type VoiceDay = { day: string; transcribed: number; refused: number };

/** The durable inbox itself, across every message kind — not only voice.
 *  Voice is what required the queue, so voice is what put every inbound
 *  message on that table; its parking lot is the cost of that. */
export type VoiceQueue = {
  /** Terminal, undecidable, waiting for a human. Never windowed away. */
  needs_review: number;
  pending: number;
  oldest_pending_seconds: number | null;
  /** Median arrival-to-completion. `drain_once` walks partitions serially, so
   *  one slow transcription delays every other conversation's next message. */
  median_lag_seconds: number | null;
};

export type VoiceUsage = {
  days: number;
  since: string;
  /** ⚠️ Zero voice notes means two different things depending on these, so
   *  they are shown rather than assumed. */
  enabled: boolean;
  configured: boolean;
  received: number;
  transcribed: number;
  refused: number;
  in_flight: number;
  /** Summed audio duration. Minutes because that is the unit Deepgram bills in. */
  audio_minutes: number;
  reasons: VoiceReason[];
  daily: VoiceDay[];
  queue: VoiceQueue;
};

export type MarketingShape = {
  key: string;
  label: string;
  hint: string;
  prompt: string;
  example: string;
  /** Meta's own word. Only `APPROVED` may be composed against — Meta reviews
   *  marketing templates by hand, so `PENDING` is the normal first answer. */
  status: string;
  rejection_reason: string | null;
};

export type MarketingReady = {
  /** Whether the restaurant's plan includes marketing at all. False means the
   *  page explains what unlocks it rather than showing a composer that
   *  refuses on submit. */
  plan_allows: boolean;
  plan_label: string | null;
  shapes: MarketingShape[];
  /** Consented diners right now. Zero means the audience has not been built
   *  yet — not that marketing is broken. */
  audience_total: number;
  price_paise_each: number;
  credit_paise: number;
};

export type MarketingSegment =
  | "everyone"
  | "lapsed"
  | "regulars"
  | "big_spenders"
  | "ordered_dish";

export type MarketingEstimateInput = {
  segment: MarketingSegment;
  days?: number;
  orders?: number;
  spend_paise?: number;
  dish?: string;
};

export type MarketingEstimate = {
  recipients: number;
  label: string;
  price_paise_each: number;
  amount_paise: number;
  credit_paise: number;
  payable_paise: number;
  /** Why it cannot be priced, in words to show the owner. */
  refused: string | null;
};

export type MarketingCampaign = {
  id: number;
  status:
    | "draft"
    | "awaiting_payment"
    | "paid"
    | "sending"
    | "sent"
    | "cancelled"
    | "failed";
  shape_key: string;
  shape_label: string;
  message: string;
  segment_label: string | null;
  recipients_quoted: number;
  price_paise_each: number;
  amount_paise: number;
  credit_applied_paise: number;
  credited_paise: number;
  sent_count: number;
  skipped_count: number;
  failed_count: number;
  created_at: string;
  paid_at: string | null;
  finished_at: string | null;
  last_error: string | null;
};

export type MarketingPayment = {
  campaign: MarketingCampaign;
  /** Ours. All three are absent when credit covered the whole amount. */
  order_id: string | null;
  /** Cashfree's, short-lived, and the only thing their SDK needs. */
  session_id: string | null;
  mode: string | null;
};

export type AuditRow = {
  id: number;
  actor_name: string;
  action: string;
  target_type: string;
  target_id: number | null;
  detail: Record<string, unknown> | null;
  created_at: string;
};

export type LeadStatus = "new" | "contacted" | "onboarded" | "declined";

export type Lead = {
  id: number;
  restaurant_name: string;
  owner_name: string;
  phone: string;
  area: string;
  cuisine: string | null;
  daily_orders: string | null;
  notes: string | null;
  status: LeadStatus;
  rep_notes: string | null;
  source: string;
  created_at: string;
  updated_at: string;
};

export type LeadPage = {
  leads: Lead[];
  total: number;
  by_status: Partial<Record<LeadStatus, number>>;
};

export type FeedbackKind = "feedback" | "feature";
export type FeedbackStatus = "new" | "reviewing" | "planned" | "done" | "closed";

export type RestaurantFeedback = {
  id: number;
  restaurant_id: number;
  restaurant_name: string;
  kind: FeedbackKind;
  status: FeedbackStatus;
  submitted_by: string;
  message: string;
  page_path: string | null;
  admin_notes: string | null;
  triaged_by: string | null;
  triaged_at: string | null;
  created_at: string;
  updated_at: string;
};

export type FeedbackPage = {
  feedback: RestaurantFeedback[];
  total: number;
  by_status: Partial<Record<FeedbackStatus, number>>;
};

export type FeedbackInput = {
  kind: FeedbackKind;
  message: string;
  page_path?: string | null;
};

export const ultraConfig = () => request<UltraConfig>("/api/ultra/config");

export const ultraStaff = () => request<Staff[]>("/api/ultra/staff");

/** README §76. One field — an email, nothing else. The server derives the
 *  console name; nobody types one any more. */
export const createStaff = (googleEmail: string) =>
  request<CreatedStaff>("/api/ultra/staff", {
    method: "POST",
    body: JSON.stringify({ google_email: googleEmail }),
  });

/** Re-point an existing account at a new Google address — the repair for a
 *  renamed or reissued Workspace account. Clears the bound subject; the next
 *  Google sign-in that matches the new address is what rebinds. */
export const reprovisionStaff = (id: number, googleEmail: string) =>
  request<Staff>(`/api/ultra/staff/${id}/email`, {
    method: "POST",
    body: JSON.stringify({ google_email: googleEmail }),
  });

export const disableStaff = (id: number) =>
  request<Staff>(`/api/ultra/staff/${id}/disable`, { method: "POST" });

export const grantGrace = (id: number, days: number) =>
  request<Staff>(`/api/ultra/staff/${id}/grace`, {
    method: "POST",
    body: JSON.stringify({ days }),
  });

export const ultraTenants = () => request<Tenant[]>("/api/ultra/restaurants");

/** What NOKVO owes one restaurant, and why.
 *
 *  ⚠️ THIS IS A PAYABLE, NOT A DASHBOARD. `app/orders/settlements.py` says the
 *  quiet part: "an order that is paid, cooked and never transferred is
 *  invisible unless somebody looks", and calls that the weakest part of the
 *  arrangement. The tab exists so looking is not optional. */
/** One fulfilment mode's share of a restaurant's balance (README §212).
 *
 *  ⚠️ **ORDERS AND FEE ARE NOT PROPORTIONAL, AND DINE-IN IS WHY.** §190 charges
 *  the ₹5 ONCE PER SITTING, so a table that had starters, mains and dessert is
 *  three orders here and ₹5 of fee. Reading this as "orders × the rate" would
 *  over-deduct a busy dining room several times a night — the figures are
 *  summed from each order's own frozen charge, never multiplied. */
export type SettlementModeRow = {
  /** "delivery" | "takeaway" | "dine_in". */
  mode: string;
  orders: number;
  gross_paise: number;
  fee_paise: number;
  owed_paise: number;
};

export type SettlementRow = {
  restaurant_id: number;
  restaurant_name: string;
  orders: number;
  /** What the diners paid across those orders, before NOKVO's cut. */
  gross_paise: number;
  /** NOKVO's charge across them — summed from the rows, never orders × a
   *  constant: since §187 the fee depends on each order's fulfilment mode. */
  fee_paise: number;
  /** `gross_paise - fee_paise`. The one figure that goes into a bank. */
  owed_paise: number;
  /** The oldest unsettled order. How late this payable is, in one field. */
  oldest_paid_at: string | null;
  /** The part of `fee_paise` the KITCHEN absorbed — the diner paid nothing for
   *  it, so it is NOT inside `gross_paise` and comes out of the kitchen's own
   *  takings. ⚠️ SPLIT FROM THE ORDERS, not from the restaurant's current
   *  switch: `orders.fee_borne_by_restaurant` is frozen at placement, so one
   *  batch can hold both arrangements (§218). */
  fee_borne_paise: number;
  /** The part the DINER paid. It IS inside `gross_paise` — NOKVO collected it
   *  on its own behalf. `fee_borne_paise + fee_from_diner_paise === fee_paise`,
   *  which is what makes the split checkable. */
  fee_from_diner_paise: number;
  /** Where the money goes. ⚠️ THE FULL ACCOUNT NUMBER, which
   *  `AdminRestaurantDetail` deliberately withholds — that surface only needs
   *  to RECOGNISE an account, this one exists to pay into it, and a masked
   *  number cannot be typed into a bank. Ultraadmin-only, and it must not be
   *  widened to the superadmin surfaces. Null when nobody has filled it in,
   *  which is a thing to chase rather than a reason to hide the debt. */
  bank_account_holder: string | null;
  bank_account_number: string | null;
  bank_ifsc: string | null;
  /** The same totals split by how the food was handed over. Sums to the
   *  figures above — which is what makes it checkable rather than decorative. */
  by_mode: SettlementModeRow[];
};

export type SettlementOrderRow = {
  code: string;
  paid_at: string | null;
  /** How the food was handed over.
   *
   *  ⚠️ **A ₹0 FEE LOOKS LIKE A BUG WITHOUT THIS.** Zero is correct on a second
   *  dine-in round — §190 charges once a sitting — and wrong on a delivery, and
   *  nothing else on the row tells those apart. */
  mode: string;
  /** What the diner paid for this order. */
  total_paise: number;
  /** NOKVO's charge on it — ₹7.50 delivered, ₹5 collected, read off the order
   *  rather than assumed, so a row that took a different charge still adds
   *  up. */
  fee_paise: number;
  /** The restaurant's SHARE — the order total minus NOKVO's service charge.
   *  What to transfer, never what the diner paid. */
  share_paise: number;
};

export type SettleResult = {
  settled: number;
  settled_paise: number;
  /** Codes that were not owed: already settled, refunded, or never accepted. */
  skipped: string[];
};

/** One batch of money on its way to a restaurant's bank.
 *
 *  ⚠️ `queued` IS A PROPOSAL AND NOTHING HAS MOVED. The decision on payouts was
 *  that everything is automated except the moment money leaves: a loop builds
 *  these, a person releases one. */
export type Payout = {
  id: number;
  restaurant_id: number;
  restaurant_name: string;
  status: "queued" | "released" | "paid" | "failed";
  amount_paise: number;
  order_count: number;
  created_at: string;
  released_at: string | null;
  paid_at: string | null;
  /** Verbatim from the gateway — "beneficiary not found", "IP not
   *  whitelisted" and "insufficient balance" need three different people to do
   *  three different things, so it is never paraphrased. */
  last_error: string | null;
  beneficiary_id: string | null;
};

export type PayoutsPage = {
  payouts: Payout[];
  /** ⚠️ THE COST OF ABSORBING REFUNDS ON ALREADY-SETTLED ORDERS. Uncapped by
   *  decision, so it is shown rather than discovered in a bank statement. */
  absorbed_refund_orders: number;
  absorbed_refund_paise: number;
  payouts_enabled: boolean;
  gateway_configured: boolean;
};

export const ultraPayouts = () => request<PayoutsPage>("/api/ultra/payouts");

/** Compute batches now instead of waiting for the loop. Queues only. */
export const ultraBuildPayouts = () =>
  request<PayoutsPage>("/api/ultra/payouts/build", { method: "POST" });

/** ⚠️ THIS MOVES MONEY AND CANNOT BE UNDONE. */
export const ultraReleasePayout = (id: number) =>
  request<Payout>(`/api/ultra/payouts/${id}/release`, { method: "POST" });

export const ultraSettlements = () =>
  request<SettlementRow[]>("/api/ultra/settlements");

export const ultraSettlementOrders = (restaurantId: number) =>
  request<SettlementOrderRow[]>(`/api/ultra/settlements/${restaurantId}`);

/** Record a bank transfer against the orders it covered.
 *
 *  ⚠️ NAMED CODES, NEVER "EVERYTHING OWED" — the server enforces it and the UI
 *  must not pretend otherwise. Settling by balance would absorb an order paid
 *  between the report being read and the button being pressed: money marked as
 *  sent that nobody sent.
 *
 *  ⚠️ AND IT ASSERTS SOMETHING THIS SYSTEM CANNOT VERIFY. Nothing checks that a
 *  transfer happened; a person is saying it did, and the audit row is who. */
export const ultraSettle = (restaurantId: number, codes: string[]) =>
  request<SettleResult>(`/api/ultra/settlements/${restaurantId}`, {
    method: "POST",
    body: JSON.stringify({ codes }),
  });

export const ultraAudit = (limit = 100) =>
  request<AuditRow[]>(`/api/ultra/audit?limit=${limit}`);

export const ultraMessages = (days = 30) =>
  request<MessageUsage>(`/api/ultra/messages?days=${days}`);

export const ultraVoice = (days = 30) =>
  request<VoiceUsage>(`/api/ultra/voice?days=${days}`);

export const submitFeedback = (body: FeedbackInput) =>
  request<RestaurantFeedback>("/api/feedback", {
    method: "POST",
    body: JSON.stringify(body),
  });

export const ultraFeedback = (options: {
  status?: FeedbackStatus;
  limit?: number;
  offset?: number;
} = {}) => {
  const params = new URLSearchParams();
  if (options.status) params.set("status", options.status);
  if (options.limit) params.set("limit", String(options.limit));
  if (options.offset) params.set("offset", String(options.offset));
  const query = params.size ? `?${params.toString()}` : "";
  return request<FeedbackPage>(`/api/ultra/feedback${query}`);
};

export const updateUltraFeedback = (
  id: number,
  body: { status?: FeedbackStatus; admin_notes?: string | null },
) =>
  request<RestaurantFeedback>(`/api/ultra/feedback/${id}`, {
    method: "PATCH",
    body: JSON.stringify(body),
  });

export const marketingReady = () => request<MarketingReady>("/api/marketing/ready");

export const marketingEstimate = (body: MarketingEstimateInput) =>
  request<MarketingEstimate>("/api/marketing/estimate", {
    method: "POST",
    body: JSON.stringify(body),
  });

export const marketingHistory = () =>
  request<MarketingCampaign[]>("/api/marketing/campaigns");

export const marketingCreate = (
  body: MarketingEstimateInput & { shape_key: string; message: string },
) =>
  request<MarketingCampaign>("/api/marketing/campaigns", {
    method: "POST",
    body: JSON.stringify(body),
  });

/** Fixes the audience and the price, and returns a Cashfree session. */
export const marketingFreeze = (id: number) =>
  request<MarketingPayment>(`/api/marketing/campaigns/${id}/freeze`, {
    method: "POST",
  });

export const marketingCancel = (id: number) =>
  request<MarketingCampaign>(`/api/marketing/campaigns/${id}/cancel`, {
    method: "POST",
  });

export const adminLeads = (options: {
  status?: LeadStatus;
  limit?: number;
  offset?: number;
} = {}) => {
  const params = new URLSearchParams();
  if (options.status) params.set("status", options.status);
  if (options.limit) params.set("limit", String(options.limit));
  if (options.offset) params.set("offset", String(options.offset));
  const query = params.size ? `?${params.toString()}` : "";
  return request<LeadPage>(`/api/admin/leads${query}`);
};

export const updateAdminLead = (
  id: number,
  body: { status?: LeadStatus; rep_notes?: string | null },
) =>
  request<Lead>(`/api/admin/leads/${id}`, {
    method: "PATCH",
    body: JSON.stringify(body),
  });

// ------------------------------------------------------- joining the network

/** What the form on `/partners` sends. Mirrors `app/schemas/partner.py:ApplyIn`.
 *
 *  ⚠️ `daily_orders` IS NOT A UNION TYPE HERE ON PURPOSE. The bands live on the
 *  server and are fetched with `joinOptions()`, so writing them out again as a
 *  TypeScript literal would be the second copy of a vocabulary — and the copy
 *  that goes stale is always the one the compiler is happiest about. */
export type JoinApplication = {
  restaurant_name: string;
  owner_name: string;
  phone: string;
  area: string;
  cuisine?: string;
  daily_orders?: string;
  notes?: string;
};

/** The bands the form's select renders, straight from the schema that
 *  validates them. */
export const joinOptions = () =>
  publicRequest<{ daily_orders: string[] }>("/api/join/options");

/** Apply to join the network.
 *
 *  ⚠️ `publicRequest`, SO `credentials: "omit"`. The person filling this in has
 *  no session and is applying for the account that would give them one; sending
 *  a cookie would imply the endpoint reads one, and it does not.
 *
 *  Answers `{ received: true }` whether the lead was new or a resubmission of
 *  one already in the table — see `app/api/partners.py`, which explains why
 *  those two must be indistinguishable from out here. */
export const applyToJoin = (application: JoinApplication) =>
  publicRequest<{ received: boolean }>("/api/join", {
    method: "POST",
    body: JSON.stringify(application),
  });

// ------------------------------------------------------------ the policies

/** One published policy document. `app/api/legal.py` owns the list. */
export type LegalDocument = {
  slug: string;
  title: string;
  /** "customer" or "restaurant" — which set it belongs to. */
  audience: string;
  version: string;
};

export type LegalDocumentBody = LegalDocument & { markdown: string };

/** Every published policy.
 *
 *  ⚠️ `publicRequest`, SO `credentials: "omit"`. A diner reads the privacy
 *  policy at checkout with no account and never will have one, a restaurant's
 *  lawyer reads the terms before onboarding, and Meta's App Review reads both.
 *  Sending a cookie would imply the endpoint reads one. It does not. */
export const legalIndex = () => publicRequest<LegalDocument[]>("/api/legal");

export const legalDocument = (slug: string) =>
  publicRequest<LegalDocumentBody>(`/api/legal/${encodeURIComponent(slug)}`);
