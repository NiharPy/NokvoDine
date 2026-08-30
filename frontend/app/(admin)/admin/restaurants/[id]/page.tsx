"use client";

import Link from "next/link";
import { useParams } from "next/navigation";
import { useCallback, useEffect, useState } from "react";

import DeleteRestaurantButton from "@/components/admin/DeleteRestaurantButton";
import DeliveryPartners from "@/components/admin/DeliveryPartners";
import RestaurantForm from "@/components/admin/RestaurantForm";
import SelfDeliveryCard from "@/components/admin/SelfDeliveryCard";
import WhatsAppCard from "@/components/admin/WhatsAppCard";
import { PageHeader } from "@/components/PageHeader";
import {
  ApiError,
  getRestaurant,
  updateRestaurant,
  type AdminRestaurantDetail,
  type AdminRestaurantInput,
} from "@/lib/api";

/**
 * One restaurant, as staff see it.
 *
 * THE WHATSAPP CARD IS READ-ONLY, and deliberately says why rather than
 * offering a button. Connecting needs the Embedded Signup flow, which is not
 * wired yet — a "Connect" button that fails in front of an owner costs more
 * trust than an honest sentence saying it is coming.
 */
function Field({ label, value }: { label: string; value: string | null }) {
  if (!value) return null;
  return (
    <div>
      <p className="text-xs uppercase tracking-wide text-neutral-500">{label}</p>
      <p className="mt-1 text-sm tabular-nums">{value}</p>
    </div>
  );
}

export default function RestaurantDetailPage() {
  const params = useParams<{ id: string }>();
  const id = Number(params.id);

  const [restaurant, setRestaurant] = useState<AdminRestaurantDetail | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [editing, setEditing] = useState(false);

  const load = useCallback(() => {
    let active = true;
    getRestaurant(id)
      .then((next) => {
        if (!active) return;
        setRestaurant(next);
        setError(null);
      })
      .catch((err) => {
        if (!active) return;
        setError(
          err instanceof ApiError ? err.message : "Could not load the restaurant.",
        );
      });
    return () => {
      active = false;
    };
  }, [id]);

  useEffect(() => load(), [load]);

  async function save(input: AdminRestaurantInput) {
    const updated = await updateRestaurant(id, input);
    setRestaurant(updated);
    setEditing(false);
  }

  if (error) {
    return (
      <>
        <PageHeader title="Restaurant" />
        <p
          role="alert"
          className="rounded-lg border border-red-500/30 bg-red-500/10 px-3 py-2 text-sm text-red-700 dark:text-red-300"
        >
          {error}
        </p>
        <Link
          href="/admin/restaurants"
          className="mt-4 inline-block text-sm text-neutral-600 underline underline-offset-4 dark:text-neutral-400"
        >
          Back to all restaurants
        </Link>
      </>
    );
  }

  if (!restaurant) {
    return <p className="text-sm text-neutral-500">Loading…</p>;
  }

  if (editing) {
    return (
      <>
        <PageHeader title={`Edit ${restaurant.name}`} />
        <RestaurantForm
          restaurant={restaurant}
          onSubmit={save}
          onCancel={() => setEditing(false)}
          submitLabel="Save changes"
        />
      </>
    );
  }

  return (
    <>
      <PageHeader
        title={restaurant.name}
        subtitle={restaurant.slug}
        action={
          <div className="flex items-start gap-2">
            <button
              onClick={() => setEditing(true)}
              className="rounded-lg border border-black/15 px-4 py-2 text-sm transition hover:bg-black/5 dark:border-white/15 dark:hover:bg-white/5"
            >
              Edit
            </button>
            {/*
              Beside Edit, but deliberately not styled like it: this is the one
              irreversible action staff have, and a destructive control that
              looks identical to a safe one beside it is a misclick waiting to
              happen. It expands in place into a confirmation rather than
              opening a modal, so the restaurant's own details stay on screen
              while the decision is being made.
            */}
            <DeleteRestaurantButton
              restaurantId={id}
              slug={restaurant.slug}
              name={restaurant.name}
            />
          </div>
        }
      />

      <section className="rounded-xl border border-black/10 bg-white p-5 dark:border-white/10 dark:bg-neutral-900">
        <h2 className="mb-4 text-sm font-semibold uppercase tracking-wide text-neutral-500">
          Details
        </h2>
        <dl className="grid gap-5 sm:grid-cols-3">
          <Field label="Cuisine" value={restaurant.cuisine} />
          <Field label="Hours" value={restaurant.hours} />
          <Field label="Delivery area" value={restaurant.delivery_area} />
          <Field label="Timezone" value={restaurant.timezone} />
          <Field label="Shop's number" value={restaurant.whatsapp_phone} />
          <Field label="Owner's number" value={restaurant.owner_phone} />
        </dl>
      </section>

      {/* Above the WhatsApp card because it is the setting most likely to
          change on a given day — a driver is on shift or they are not. */}
      <SelfDeliveryCard restaurant={restaurant} onChange={setRestaurant} />

      {/* Directly under the switch, and only while it is on: a rider list on a
          restaurant routed to couriers is a form that can never do anything. */}
      <DeliveryPartners
        restaurantId={id}
        enabled={restaurant.self_delivery}
      />

      <WhatsAppCard restaurantId={id} />

      <Link
        href="/admin/restaurants"
        className="mt-6 inline-block text-sm text-neutral-600 underline underline-offset-4 dark:text-neutral-400"
      >
        Back to all restaurants
      </Link>
    </>
  );
}
