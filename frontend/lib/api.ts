/**
 * Client for the FastAPI backend.
 *
 * Every call sends `credentials: "include"` because the session lives in an
 * httpOnly cookie the browser will not attach on a cross-origin request
 * otherwise. The backend must allow this exact origin — see `cors_origins`
 * in backend/app/core/config.py.
 */

const API_URL = process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000";

export type User = {
  id: number;
  name: string;
  restaurant_id: number | null;
  created_at: string;
};

// All *_paise fields are integer paise. Format with lib/money.ts at the point
// of display only — never round-trip a formatted string back into a number.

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

export const signup = (name: string, password: string) =>
  request<User>("/api/auth/signup", {
    method: "POST",
    body: JSON.stringify({ name, password }),
  });

export const login = (name: string, password: string) =>
  request<User>("/api/auth/login", {
    method: "POST",
    body: JSON.stringify({ name, password }),
  });

export const logout = () => request<void>("/api/auth/logout", { method: "POST" });

export const me = () => request<User>("/api/auth/me");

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

/** Statuses where signup is still in flight, so the page should keep polling. */
export const CONNECTION_IN_PROGRESS: readonly ConnectionStatus[] = [
  "pending",
  "link_sent",
  "awaiting_meta",
] as const;

export const getWhatsAppConnection = () =>
  request<WhatsAppConnection>("/api/whatsapp/connection");

export const connectWhatsApp = () =>
  request<WhatsAppConnection>("/api/whatsapp/connect", { method: "POST" });

export const refreshWhatsApp = () =>
  request<WhatsAppConnection>("/api/whatsapp/refresh", { method: "POST" });

export const disconnectWhatsApp = () =>
  request<WhatsAppConnection>("/api/whatsapp/connection", { method: "DELETE" });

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
