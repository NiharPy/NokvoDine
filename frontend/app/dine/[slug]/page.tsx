import type { Metadata } from "next";
import { notFound } from "next/navigation";
import { RestaurantPage } from "@/components/dine/RestaurantPage";

type Props = { params: Promise<{ slug: string }> };

export async function generateMetadata({ params }: Props): Promise<Metadata> {
  const { slug } = await params;
  const title = "Kitchen menu & details — NOKVO Dine";
  const description = "Explore the menu, prices, specialties, opening hours and location. Order directly with the kitchen on WhatsApp.";
  const path = `/dine/${encodeURIComponent(slug)}`;
  return {
    title, description, alternates: { canonical: path },
    openGraph: { title, description, url: path },
    twitter: { card: "summary_large_image", title, description },
  };
}

export default async function KitchenPage({ params }: Props) {
  const { slug } = await params;
  if (!slug || slug.length > 64) notFound();
  // The client fetch mounts only after the shared layout's location choice.
  return <RestaurantPage key={slug} slug={slug} />;
}
