"use client";

import Link from "next/link";
import { useParams } from "next/navigation";
import { useCallback, useEffect, useState } from "react";

import DeleteRestaurantButton from "@/components/admin/DeleteRestaurantButton";
import DeliveryPartners from "@/components/admin/DeliveryPartners";
import RestaurantForm from "@/components/admin/RestaurantForm";
import SelfDeliveryCard from "@/components/admin/SelfDeliveryCard";
import SubscriptionCard from "@/components/admin/SubscriptionCard";
import TermsCard from "@/components/admin/TermsCard";
import SettlementCard from "@/components/admin/SettlementCard";
import WalletCard from "@/components/admin/WalletCard";
import MenuJSONPaste from "@/components/menu/MenuJSONPaste";
import WhatsAppCard from "@/components/admin/WhatsAppCard";
import { PageHeader } from "@/components/PageHeader";
import {
  ApiError,
  getRestaurantWallet,
  staffMenuJSON,
  type Wallet,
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
  // ⚠️ `null` IS TWO DIFFERENT THINGS HERE, and only the second is rendered as
  // "no wallet": not loaded yet, and loaded-and-absent. The card is only
  // mounted once the restaurant has loaded, by which point this has settled —
  // which is why they are fetched together rather than independently.
  const [wallet, setWallet] = useState<Wallet | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [editing, setEditing] = useState(false);

  const load = useCallback(() => {
    let active = true;
    Promise.all([getRestaurant(id), getRestaurantWallet(id)])
      .then(([next, purse]) => {
        if (!active) return;
        setRestaurant(next);
        setWallet(purse);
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

      {/* ⚠️ FIRST OF THE CARDS, BECAUSE IT IS THE ONE THAT DECIDES WHETHER
          ANYTHING ELSE ON THIS PAGE MATTERS. A restaurant that has not paid
          does not trade at all (§124), so its delivery settings and menu are
          arrangements for a kitchen nobody can order from. It is also the only
          card that can be acted on from here — the payment can be taken. */}
      {/* ⚠️ BESIDE THE SUBSCRIPTION CARD, BECAUSE THE TWO ARE THE GO-LIVE GATE
          AND NEITHER OPENS A KITCHEN ALONE. `golive.ready_to_open` takes
          acceptance AND payment — whichever lands second opens it — so a rep
          looking at "why can this restaurant not trade" needs both answers in
          one place. §208. */}
      <div className="mt-6 space-y-4">
        <TermsCard restaurantId={id} />
        <SubscriptionCard restaurantId={id} />
        <SettlementCard restaurant={restaurant} onSave={async (input) => {
          const updated = await updateRestaurant(id, input);
          setRestaurant(updated);
          return updated;
        }} />
      </div>

      {/* Above the WhatsApp card because it is the setting most likely to
          change on a given day — a driver is on shift or they are not. */}
      {/* Above the switch, because it is the reason the switch may refuse:
          a restaurant cannot go in-house while the wallet still holds money. */}
      <WalletCard
        restaurantId={id}
        wallet={wallet}
        onChange={setWallet}
      />

      <SelfDeliveryCard restaurant={restaurant} onChange={setRestaurant} />

      {/* ⚠️ NO LONGER GATED (README §145). The rider list used to be hidden
          unless self-delivery was on, because a roster on a courier-routed
          restaurant is a form that can never do anything. Every restaurant is
          on its own rider now, so the gate could only ever hide the control
          that matters most. */}
      <DeliveryPartners restaurantId={id} enabled />

      {/* Onboarding's fastest path to a working menu, and the reason this sits
          in the staff console at all: a rep filling a restaurant in has the
          menu in front of them and no owner account to sign into yet. */}
      <div className="mt-6">
        <MenuJSONPaste base={staffMenuJSON(id)} />
      </div>

      <WhatsAppCard restaurantId={id} restaurantName={restaurant.name} />

      <Link
        href="/admin/restaurants"
        className="mt-6 inline-block text-sm text-neutral-600 underline underline-offset-4 dark:text-neutral-400"
      >
        Back to all restaurants
      </Link>
    </>
  );
}
