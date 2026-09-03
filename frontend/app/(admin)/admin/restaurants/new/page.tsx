"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useState } from "react";

import DocumentUpload, {
  missingRequired,
} from "@/components/admin/DocumentUpload";
import EmbeddedSignup from "@/components/admin/EmbeddedSignup";
import PlanPicker from "@/components/admin/PlanPicker";
import MenuImport from "@/components/menu/MenuImport";
import RestaurantForm from "@/components/admin/RestaurantForm";
import { PageHeader } from "@/components/PageHeader";
import {
  ApiError,
  onboardRestaurant,
  staffImports,
  type AdminRestaurantInput,
  type OnboardResult,
  type StagedDocument,
} from "@/lib/api";

/**
 * Onboarding a restaurant: details, then the owner's signup, in one visit.
 *
 * ONE FLOW BECAUSE IT IS ONE ACT. A restaurant with no WhatsApp connection
 * cannot take an order — it would sit in the list looking real, holding a slug,
 * doing nothing. So nothing is saved until Meta returns a code, and the form
 * below is held in this component rather than posted on its own.
 *
 * The rep fills in step one, hands the laptop over for step two, and takes it
 * back to a live restaurant.
 *
 * IT DOES NOT REDIRECT ON SUCCESS ANY MORE. It used to jump straight to the
 * restaurant's detail page, which threw away the one fact the rep needs while
 * the owner is still sitting there: the owner's console account was created by
 * that same call, and its name is in the response and nowhere else. Since
 * owners sign in with a WhatsApp one-time code and cannot be sent a password,
 * "here is how you get in" is a sentence somebody has to say out loud before
 * the laptop closes.
 */
export default function NewRestaurantPage() {
  const router = useRouter();
  const [details, setDetails] = useState<AdminRestaurantInput | null>(null);
  const [plan, setPlan] = useState<string | null>(null);
  const [staged, setStaged] = useState<Record<string, StagedDocument>>({});
  // ⚠️ THE PLAN AND THE DOCUMENTS ARE HELD HERE, NOT POSTED AS THEY ARE
  // CHOSEN, for the same reason the details are: nothing is saved until the
  // owner has connected their number. The FILES are already in storage by then
  // — they have to be, because a handle cannot name an object that does not
  // exist — and the server discards them if the create fails.
  const ready = Boolean(details?.name) && Boolean(plan) &&
    missingRequired(staged).length === 0;
  const [problem, setProblem] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [done, setDone] = useState<OnboardResult | null>(null);

  async function onCode(
    code: string,
    hints: { waba_id?: string; phone_number_id?: string },
  ) {
    if (!details?.name) return;
    setBusy(true);
    setProblem(null);
    try {
      const result = await onboardRestaurant({
        restaurant: { ...details, name: details.name },
        code,
        plan_code: plan!,
        documents: Object.values(staged).map((d) => d.handle),
        // Hints only. The server derives the real WABA from the token and
        // refuses one these name but the grant does not cover.
        waba_id: hints.waba_id,
        phone_number_id: hints.phone_number_id,
      });
      setDone(result);
      setBusy(false);
    } catch (err) {
      setProblem(
        err instanceof ApiError
          ? err.message
          : "Could not finish onboarding this restaurant.",
      );
      setBusy(false);
    }
  }

  if (done) return <Finished result={done} />;

  return (
    <>
      <PageHeader
        title="Onboard a restaurant"
        subtitle="Details first, then the owner connects their WhatsApp."
      />

      {problem && (
        <p
          role="alert"
          className="mb-5 max-w-2xl rounded-lg border border-red-500/30 bg-red-500/10 px-3 py-2 text-sm text-red-700 dark:text-red-300"
        >
          {problem}
        </p>
      )}

      {!details ? (
        <>
          <p className="mb-5 max-w-prose text-sm text-neutral-600 dark:text-neutral-400">
            <strong>Step 1 of 4.</strong> Nothing is saved yet — the restaurant
            is created only once the owner has connected their number.
          </p>
          <RestaurantForm
            restaurant={null}
            onSubmit={async (input) => setDetails(input)}
            onCancel={() => router.push("/admin/restaurants")}
            submitLabel="Next: choose a plan"
          />
        </>
      ) : (
        <div className="max-w-3xl space-y-8">
          <p className="text-sm text-neutral-600 dark:text-neutral-400">
            {details.name} —{" "}
            <button
              onClick={() => setDetails(null)}
              className="underline underline-offset-4"
            >
              change the details
            </button>
          </p>

          <section>
            <p className="mb-3 text-xs font-medium uppercase tracking-wide text-neutral-500">
              Step 2 of 4
            </p>
            <PlanPicker value={plan} onChange={setPlan} />
          </section>

          <section>
            <p className="mb-3 text-xs font-medium uppercase tracking-wide text-neutral-500">
              Step 3 of 4
            </p>
            <DocumentUpload staged={staged} onChange={setStaged} />
          </section>

          <section>
            <p className="mb-3 text-xs font-medium uppercase tracking-wide text-neutral-500">
              Step 4 of 4
            </p>
            {/* ⚠️ THE SIGNUP IS DISABLED UNTIL THE REST IS DONE, and that is
                not politeness. Meta's code is SINGLE-USE: letting the rep
                complete the popup with a plan or a PAN card missing spends it
                on a request the server will refuse, and the owner has to walk
                back through the whole popup. */}
            {!ready && (
              <p className="mb-3 rounded-lg border border-amber-500/40 bg-amber-50 px-3 py-2 text-sm text-amber-900 dark:bg-amber-950/30 dark:text-amber-200">
                {!plan
                  ? "Choose a plan first."
                  : `Still needed: ${missingRequired(staged).join(", ")}.`}{" "}
                The WhatsApp signup can only be used once, so finish these
                before starting it.
              </p>
            )}
            <EmbeddedSignup
              restaurantName={details.name ?? "this restaurant"}
              onCode={onCode}
              disabled={busy || !ready}
            />
          </section>

          {busy && (
            <p className="mt-4 text-sm text-neutral-500">
              Connecting the number and creating the restaurant…
            </p>
          )}
        </div>
      )}
    </>
  );
}

/**
 * What to tell the owner before the laptop closes.
 *
 * The refusal cases are spelled out rather than reduced to "something went
 * wrong", because each has a different fix and the rep is the only person who
 * can apply it while still in the room. A restaurant that is connected but
 * whose owner cannot sign in is a support call three days later, and nothing
 * in the console would otherwise say it had happened.
 */
function Finished({ result }: { result: OnboardResult }) {
  const { restaurant, whatsapp, owner, terms_url } = result;

  const REFUSALS: Record<string, string> = {
    is_staff: "The signup was completed with a NOKVO staff Facebook account — probably this laptop's, rather than the owner's. Nothing was attached to that staff account. Reconnect WhatsApp with the owner signing in as themselves.",
    runs_another: "That Facebook account already runs a different restaurant on NOKVO, so it was left where it is. The owner needs a Facebook account of their own for this one.",
    no_user: "Meta's grant didn't name a person, so no owner account could be created. The restaurant is connected — reconnect WhatsApp with the owner signed in to give them access.",
  };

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
              One thing left — the owner has to do this
            </h2>
            <p className="mt-2 text-sm text-amber-900 dark:text-amber-100">
              <strong>{restaurant.name} cannot take orders yet.</strong> The
              owner must accept the terms on their own phone. Send them this
              link, or let them scan it — do not open it yourself.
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
              The link works for 24 hours. Orders switch on the moment they
              accept.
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
          <Link
            href="/admin/restaurants/new"
            className="rounded-lg border border-black/15 px-4 py-2 text-sm transition hover:bg-black/5 dark:border-white/15 dark:hover:bg-white/5"
          >
            Onboard another
          </Link>
        </div>
      </div>
    </>
  );
}
