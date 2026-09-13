"use client";

import Link from "next/link";

import MenuImport from "@/components/menu/MenuImport";
import { PageHeader } from "@/components/PageHeader";
import {
  staffImports,
  type ConnectResult,
  type CreatedRestaurant,
} from "@/lib/api";

import PidgeConnect from "./PidgeConnect";
import type { Draft } from "./draft";

/**
 * What to tell the owner before the laptop closes.
 *
 * ⚠️ THE FLOW DOES NOT REDIRECT ON SUCCESS, and this screen is why. It used to
 * jump to the restaurant's detail page, throwing away the one fact the rep
 * needs while the owner is still sitting there: their console account was
 * created by that same call and its name is in this response and nowhere else.
 * Owners sign in with Facebook and cannot be sent a password, so "here is how
 * you get in" is a sentence somebody has to say out loud.
 *
 * The refusal cases are spelled out rather than reduced to "something went
 * wrong", because each has a different fix and the rep is the only person who
 * can apply it while still in the room.
 */
const REFUSALS: Record<string, string> = {
  is_staff:
    "The signup was completed with a NOKVO staff Facebook account — probably this laptop's, rather than the owner's. Nothing was attached to that staff account. Reconnect WhatsApp with the owner signing in as themselves.",
  runs_another:
    "That Facebook account already runs a different restaurant on NOKVO, so it was left where it is. The owner needs a Facebook account of their own for this one.",
  no_user:
    "Meta's grant didn't name a person, so no owner account could be created. The restaurant is connected — reconnect WhatsApp with the owner signed in to give them access.",
};

export default function Finished({
  result,
  created,
  draft,
  onAnother,
}: {
  result: ConnectResult;
  /** The create step's response, which carries the terms link.
   *
   *  ⚠️ IT CANNOT COME FROM `result`. The terms token is stored only as a hash,
   *  so its plaintext exists for exactly one moment — the response to
   *  `POST /restaurants`, three steps earlier. Re-minting it here would
   *  silently invalidate the link a rep may already have read out. */
  created: CreatedRestaurant | null;
  /** ⚠️ THE DRAFT OUTLIVES THE CREATE, AND IT HAS TO. Pidge needs coverage —
   *  city, state, pincode, a centre and a radius — and Google returned all of
   *  it on the location step. Re-deriving it from `result.restaurant` would
   *  lose city/state/pincode, which are not columns on `restaurants`. */
  draft: Draft;
  /** ⚠️ A CALLBACK, NOT A LINK BACK TO THIS ROUTE. "Onboard another" used to be
   *  a `<Link>` to the page it is already on, so Next had nothing to navigate
   *  to and the success screen simply stayed put — a dead end at the exact
   *  moment a rep has a second restaurant to do. Resetting the state is what
   *  was actually meant. */
  onAnother: () => void;
}) {
  const { restaurant, whatsapp, owner } = result;
  const terms_url = created?.terms_url ?? null;

  return (
    <>
      <PageHeader
        title={`${restaurant.name} is connected`}
        subtitle={`WhatsApp is ${whatsapp.status === "live" ? "live" : whatsapp.status.replace("_", " ")}.`}
      />

      <div className="max-w-2xl">
        {/* ⚠️ FIRST ON THE PAGE, BECAUSE THE KITCHEN IS SHUT UNTIL IT IS DONE.
            The restaurant is created with `accepts_orders = false` and stays
            that way until the OWNER accepts on their OWN phone. A rep who
            closes the laptop here leaves a restaurant that looks connected and
            cannot take a single order — so this cannot be below the fold. */}
        {terms_url && (
          <section className="mb-5 rounded-xl border border-amber-500/40 bg-amber-50 p-5 dark:bg-amber-950/25">
            <h2 className="text-sm font-semibold uppercase tracking-wide text-amber-900 dark:text-amber-200">
              Owner approval needed
            </h2>
            <p className="mt-2 text-sm text-amber-900 dark:text-amber-100">
              <strong>{restaurant.name} cannot take orders yet.</strong> The
              first month is paid and WhatsApp is connected, but the owner must
              still accept the terms on their own phone. Send them this link, or
              let them scan it — do not open it yourself.
            </p>
            <div className="mt-3 flex flex-wrap items-center gap-2">
              <code className="min-w-0 flex-1 truncate rounded-lg bg-white/70 px-3 py-2 font-mono text-xs dark:bg-black/30">
                {terms_url}
              </code>
              <button
                onClick={() => navigator.clipboard?.writeText(terms_url)}
                className="rounded-lg border border-amber-700/30 px-3 py-2 text-sm font-medium text-amber-900 dark:text-amber-100"
              >
                Copy
              </button>
            </div>
            <p className="mt-2 text-xs text-amber-800 dark:text-amber-300">
              The link works for 24 hours. After that, finish the delivery and
              menu setup below before sending traffic to the restaurant.
            </p>
          </section>
        )}

        {owner.can_sign_in ? (
          <section className="rounded-xl border border-emerald-500/30 bg-emerald-500/5 p-5">
            <h2 className="text-sm font-semibold uppercase tracking-wide text-emerald-700 dark:text-emerald-300">
              Tell the owner this
            </h2>
            <p className="mt-3 text-base">
              They sign in at the console with{" "}
              <strong>Continue with Facebook</strong>, using the same Facebook
              account they just signed in with.
            </p>
            <p className="mt-2 text-sm text-neutral-600 dark:text-neutral-400">
              There is no password, and nothing was emailed. Their console
              account is <strong>{owner.name}</strong>.
            </p>
          </section>
        ) : (
          <section className="rounded-xl border border-amber-500/30 bg-amber-500/5 p-5">
            <h2 className="text-sm font-semibold uppercase tracking-wide text-amber-700 dark:text-amber-300">
              The owner cannot sign in yet
            </h2>
            <p className="mt-3 max-w-prose text-sm text-neutral-700 dark:text-neutral-300">
              {REFUSALS[owner.outcome] ??
                "No owner account was created for this restaurant."}
            </p>
          </section>
        )}

        {/* ⚠️ ONLY FOR A COURIER RESTAURANT. A kitchen with its own rider has no
            Pidge account, no wallet and no courier to book — offering the form
            would invite a rep to attach one that nothing will ever use. */}
        {!restaurant.self_delivery && (
          <div className="mt-6">
            <PidgeConnect
              restaurantId={restaurant.id}
              coverage={{
                latitude: restaurant.latitude,
                longitude: restaurant.longitude,
                radius_km: restaurant.delivery_radius_km,
                city: draft.city,
                state: draft.state,
                pincode: draft.pincode,
              }}
            />
          </div>
        )}

        {/* THE MOMENT THE MENU IS IN THE ROOM. The rep is standing with the
            owner and the printed menu right now; asking them to come back for
            it is asking for a restaurant that is connected and has nothing to
            sell. Optional, because a connected restaurant is already a
            successful visit. */}
        <div className="mt-6">
          <MenuImport base={staffImports(restaurant.id)} />
        </div>

        <div className="mt-6 flex gap-3">
          <Link
            href={`/admin/restaurants/${restaurant.id}`}
            className="rounded-lg bg-neutral-900 px-4 py-2 text-sm font-medium text-white transition hover:bg-neutral-700 dark:bg-white dark:text-neutral-900 dark:hover:bg-neutral-200"
          >
            Open {restaurant.name}
          </Link>
          <button
            onClick={onAnother}
            className="rounded-lg border border-black/15 px-4 py-2 text-sm transition hover:bg-black/5 dark:border-white/15 dark:hover:bg-white/5"
          >
            Onboard another
          </button>
        </div>
      </div>
    </>
  );
}
