"use client";

import { useParams, useRouter, useSearchParams } from "next/navigation";
import { useEffect, useState } from "react";

import EmbeddedSignup from "@/components/admin/EmbeddedSignup";
import { PageHeader } from "@/components/PageHeader";
import {
  ApiError,
  connectWhatsApp,
  getRestaurant,
  getSubscription,
  type AdminRestaurantDetail,
  type SubscriptionView,
} from "@/lib/api";

/**
 * Where PayU sends the browser back, and where the WABA finally gets linked.
 *
 * ⚠️ A PAGE RATHER THAN A WIZARD STEP, BECAUSE THE BROWSER LEFT THE BUILDING.
 * Checkout is a form POST to PayU's own domain; the trip back is a fresh
 * navigation the API redirects into. The wizard's draft is irrelevant by then —
 * the restaurant exists, and its id is in the URL.
 *
 * ⚠️ THE QUERY STRING IS A HINT, NOT EVIDENCE. `?paid=1` comes from a redirect
 * this page cannot verify, so it is used only to choose an opening sentence.
 * Whether the restaurant may actually be connected is re-read from the server,
 * and the server refuses the connect call anyway if the money did not arrive.
 */
export default function ConnectPage() {
  const params = useParams<{ id: string }>();
  const search = useSearchParams();
  const router = useRouter();
  const restaurantId = Number(params.id);

  const [restaurant, setRestaurant] = useState<AdminRestaurantDetail | null>(
    null,
  );
  const [subscription, setSubscription] = useState<SubscriptionView | null>(
    null,
  );
  const [problem, setProblem] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [loading, setLoading] = useState(true);

  async function refresh() {
    try {
      const [detail, sub] = await Promise.all([
        getRestaurant(restaurantId),
        getSubscription(restaurantId),
      ]);
      setRestaurant(detail);
      setSubscription(sub);
    } catch (err) {
      setProblem(
        err instanceof ApiError ? err.message : "Could not load this restaurant.",
      );
    } finally {
      setLoading(false);
    }
  }

  // ⚠️ THE BAD-ID CASE IS DERIVED, NOT STORED. Writing it into state from
  // inside the effect is a synchronous setState in an effect body, which is
  // the cascading-render pattern the lint rule exists for — and it is
  // unnecessary here, because whether a URL segment parses is a pure function
  // of the URL.
  // The rule is suppressed rather than worked around, and its own message says
  // why it does not apply: loading a restaurant and its subscription at mount
  // IS "subscribe for updates from some external system", performed once.
  // `refresh` awaits before it writes anything, so there is no synchronous
  // setState here to cascade — the rule cannot see through the call. Same
  // suppression, same reasoning, as the onboarding wizard's restore effect.
  useEffect(() => {
    if (!Number.isFinite(restaurantId)) return;
    // eslint-disable-next-line react-hooks/set-state-in-effect -- see above
    void refresh();
    // eslint-disable-next-line react-hooks/exhaustive-deps -- one load per id
  }, [restaurantId]);

  async function onCode(
    code: string,
    hints: { waba_id?: string; phone_number_id?: string },
  ) {
    setBusy(true);
    setProblem(null);
    try {
      await connectWhatsApp(restaurantId, {
        code,
        // Hints only. The server derives the real WABA from the token and
        // refuses one these name but the grant does not cover.
        waba_id: hints.waba_id,
        phone_number_id: hints.phone_number_id,
      });
      router.push(`/admin/restaurants/${restaurantId}`);
    } catch (err) {
      setProblem(
        err instanceof ApiError
          ? err.message
          : "Could not connect this restaurant's WhatsApp.",
      );
      setBusy(false);
    }
  }

  if (!Number.isFinite(restaurantId)) {
    return (
      <p className="text-sm text-red-700 dark:text-red-300">
        That is not a restaurant id.
      </p>
    );
  }

  if (loading) {
    return <p className="text-sm text-neutral-500">Loading…</p>;
  }

  // ⚠️ READ FROM THE SERVER, NOT FROM `?paid=1`. The redirect is unverifiable.
  const paid = Boolean(subscription && subscription.charges_collected > 0);
  const failed = search.get("pending") === "1" && !paid;

  return (
    <>
      <PageHeader
        title={`Connect ${restaurant?.name ?? "this restaurant"}`}
        subtitle={
          paid
            ? "Payment received. One step left — link the WhatsApp number."
            : "Waiting for the first payment before WhatsApp can be connected."
        }
      />

      {problem && (
        <p className="mb-5 max-w-2xl rounded-lg border border-red-500/40 bg-red-50 px-3 py-2 text-sm text-red-900 dark:bg-red-950/30 dark:text-red-200">
          {problem}
        </p>
      )}

      {failed && (
        <p className="mb-5 max-w-2xl rounded-lg border border-amber-500/40 bg-amber-50 px-3 py-2 text-sm text-amber-900 dark:bg-amber-950/30 dark:text-amber-200">
          That payment did not go through. Nothing was charged.{" "}
          <button
            onClick={() => router.push(`/admin/restaurants/${restaurantId}`)}
            className="underline underline-offset-4"
          >
            Open the restaurant
          </button>{" "}
          to try again.
        </p>
      )}

      {!paid && !failed && (
        <p className="mb-5 max-w-2xl rounded-lg border border-amber-500/40 bg-amber-50 px-3 py-2 text-sm text-amber-900 dark:bg-amber-950/30 dark:text-amber-200">
          {/* A UPI mandate can be approved on the owner's phone minutes after
              checkout closes, so "not yet" is a normal state rather than a
              failure — and the reconciler is what resolves it. */}
          {subscription?.blocking ??
            "This restaurant has not paid yet."}{" "}
          If the owner approved a UPI mandate on their phone, it can take a few
          minutes to land.{" "}
          <button
            onClick={() => void refresh()}
            className="underline underline-offset-4"
          >
            Check again
          </button>
        </p>
      )}

      <div className="max-w-xl">
        <EmbeddedSignup
          restaurantName={restaurant?.name ?? "this restaurant"}
          onCode={onCode}
          disabled={busy || !paid}
        />
        {busy && (
          <p className="mt-4 text-sm text-neutral-500">
            Connecting the number…
          </p>
        )}
      </div>
    </>
  );
}
