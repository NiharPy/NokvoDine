/**
 * Client for the FastAPI backend.
 *
 * Every call sends `credentials: "include"` because the session lives in an
 * httpOnly cookie the browser will not attach on a cross-origin request
 * otherwise. The backend must allow this exact origin — see `cors_origins`
 * in backend/app/core/config.py.
 */

const API_URL = process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000";

export type Role = "owner" | "superadmin";

export type User = {
  id: number;
  name: string;
  restaurant_id: number | null;
  /** Decides which console to render. It never decides what is allowed —
   *  FastAPI authorises every request regardless. */
  role: Role;
  /** Which proofs of identity this account has. Both are needed by the
   *  account screen: one to offer linking, the other to refuse an unlink that
   *  would leave nobody able to sign in. The Facebook id itself is never
   *  sent — there is no reason to publish an account key. */
  facebook_linked: boolean;
  has_password: boolean;
  created_at: string;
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
  "out_for_delivery",
  "completed",
] as const;

/** What the restaurant reads on the board. */
export const ORDER_STATUS_LABELS: Record<OrderStatus, string> = {
  new: "New",
  preparing: "In the kitchen",
  out_for_delivery: "Out for delivery",
  completed: "Delivered",
  cancelled: "Cancelled",
};

/** The wording on the button that moves an order one step forward. */
export const ORDER_ADVANCE_LABELS: Partial<Record<OrderStatus, string>> = {
  new: "Start cooking",
  preparing: "Send out",
  out_for_delivery: "Mark delivered",
};

/** One step forward, or null at the end of the line or off it. */
export function nextStatus(current: OrderStatus): OrderStatus | null {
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
  return current === "new" || current === "preparing";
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

// `signup()` was deleted with `POST /api/auth/signup` on 2026-08-27. Nothing
// self-serve creates a console account: a restaurant's is created by the
// Embedded Signup that connects it, a NOKVO staff account by
// `python -m app.promote --create`.

/** NOKVO STAFF ONLY. The server answers 403 for a restaurant account even when
 *  the password is right — owners sign in with `facebookLogin`. */
export const login = (name: string, password: string) =>
  request<User>("/api/auth/login", {
    method: "POST",
    body: JSON.stringify({ name, password }),
  });

export const logout = () => request<void>("/api/auth/logout", { method: "POST" });

export const me = () => request<User>("/api/auth/me");

/** Set or change the password. `current` is required by the server whenever
 *  the account already has one — an account created through Facebook has none
 *  to supply, which is what makes unlinking possible at all. */
export const setPassword = (newPassword: string, current?: string) =>
  request<User>("/api/auth/password", {
    method: "PUT",
    body: JSON.stringify({ new_password: newPassword, current_password: current }),
  });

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

/** Attach Facebook to the account already signed in. Which account is decided
 *  by the session cookie — it is never named in the body. */
export const linkFacebook = (code: string) =>
  request<User>("/api/auth/facebook/link", {
    method: "POST",
    body: JSON.stringify({ code }),
  });

/** Refused by the server when the account has no password, since that would
 *  leave no way to sign in at all. */
export const unlinkFacebook = () =>
  request<User>("/api/auth/facebook/link", { method: "DELETE" });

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

// ---------------------------------------------------------------- orders

export const getOrders = (status?: OrderStatus) =>
  request<Order[]>(`/api/orders${status ? `?status=${status}` : ""}`);

export const setOrderStatus = (id: number, status: OrderStatus) =>
  request<Order>(`/api/orders/${id}`, {
    method: "PATCH",
    body: JSON.stringify({ status }),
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
};


export const getWhatsAppConnection = () =>
  request<WhatsAppConnection>("/api/whatsapp/connection");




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
  id: number;
  slug: string;
  name: string;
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
  whatsapp_phone: string | null;
  owner_phone: string | null;
  /** What the kitchen calls itself. Read by discovery, not decoration —
   *  matched against a diner's words alongside name, cuisine and area. */
  tags: string[];
  is_demo: boolean;
  created_at: string;
};

/** What a staff member may set. `slug` only on create; `is_demo` never. */
export type AdminRestaurantInput = {
  name?: string;
  slug?: string;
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
  whatsapp_phone?: string | null;
  owner_phone?: string | null;
  /** Sent even when empty: on PATCH an absent field means "leave it alone",
   *  so omitting an empty list would make clearing the last tag impossible. */
  tags?: string[];
};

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

export const createRestaurant = (body: AdminRestaurantInput) =>
  request<AdminRestaurantDetail>("/api/admin/restaurants", {
    method: "POST",
    body: JSON.stringify(body),
  });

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
export type OnboardInput = {
  restaurant: AdminRestaurantInput & { name: string };
  code: string;
  waba_id?: string;
  phone_number_id?: string;
};

/** What became of the owner's console account, created by this same call.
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

export type OnboardResult = {
  restaurant: AdminRestaurantDetail;
  whatsapp: WhatsAppConnection;
  owner: OwnerAccount;
};

export const onboardRestaurant = (body: OnboardInput) =>
  request<OnboardResult>("/api/admin/restaurants/onboard", {
    method: "POST",
    body: JSON.stringify(body),
  });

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
