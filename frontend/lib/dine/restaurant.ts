import type { PlaceDish } from "@/lib/dine/places";

export type MenuDish = PlaceDish & {
  option_groups: {
    title: string;
    min_select: number;
    max_select: number;
    options: { name: string; price_delta_paise: number; available: boolean }[];
  }[];
};
export type RestaurantProfile = {
  slug: string;
  name: string;
  cuisine: string | null;
  locality: string | null;
  area: string | null;
  address: string | null;
  city: string | null;
  latitude: number | null;
  longitude: number | null;
  cover_image_url: string | null;
  gallery_image_urls: string[];
  tags: string[];
  whatsapp_phone: string | null;
  is_demo: boolean;
  hours: string | null;
  opens_at: string | null;
  closes_at: string | null;
  timezone: string;
  open_now: boolean | null;
  accepts_orders: boolean;
  prep_time_minutes: number;
  categories: { slug: string; title: string; dishes: MenuDish[] }[];
};

export async function fetchRestaurant(slug: string, signal: AbortSignal): Promise<RestaurantProfile | null> {
  const api = process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000";
  const response = await fetch(`${api}/api/discovery/restaurants/${encodeURIComponent(slug)}`, {
    signal, headers: { Accept: "application/json" }, credentials: "omit", cache: "no-store",
  });
  if (response.status === 404) return null;
  if (!response.ok) throw new Error(`Restaurant ${response.status}`);
  return response.json();
}
