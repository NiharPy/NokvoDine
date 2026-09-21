/**
 * Opening Cashfree's checkout, in one place.
 *
 * ⚠️ **THE SDK IS LOADED ON DEMAND, NOT AT MODULE SCOPE.** Two console pages
 * take payments — the onboarding pay step and the marketing composer — and
 * neither is on a path most sessions ever visit. Importing at module scope
 * would put a payment SDK in the bundle of every page that happens to share a
 * chunk with them.
 *
 * ⚠️ **AND THE MODE COMES FROM THE SERVER, NEVER FROM A BUILD FLAG.** The
 * session id was minted against one environment and is meaningless in the
 * other; a frontend that hardcoded `production` would hand a sandbox session to
 * the live gateway and fail with nothing useful said. `api/billing.py` returns
 * the mode beside the session for exactly this reason.
 */

export type CheckoutMode = string;

/**
 * The server's mode string as the SDK's vocabulary.
 *
 * ⚠️ **NORMALIZED ONCE, THEN USED FOR BOTH CALLS.** Every checkout method in
 * cashfree.js v3 compares the `mode` in its options against the one the factory
 * was constructed with and refuses on a mismatch — `"mode not equals to context,
 * mode shoud be …"`, which surfaces to a rep as a blank failure. Normalizing in
 * one place and handing the SAME value to `load` and to the checkout is the only
 * way those two cannot drift.
 */
function sdkMode(mode: CheckoutMode): "sandbox" | "production" {
  return mode === "production" ? "production" : "sandbox";
}

/** Load the SDK against one mode, and hand that mode back for the call. */
async function gateway(mode: CheckoutMode) {
  const { load } = await import("@cashfreepayments/cashfree-js");
  const resolved = sdkMode(mode);
  const cashfree = await load({ mode: resolved });
  if (!cashfree) throw new Error("Could not load the payment gateway.");
  return { cashfree, mode: resolved };
}

/** Open Cashfree's hosted checkout in this tab. Resolves only on failure. */
export async function openCheckout(
  sessionId: string,
  mode: CheckoutMode,
): Promise<void> {
  if (!sessionId) throw new Error("The gateway returned no payment session.");
  const { cashfree, mode: resolved } = await gateway(mode);

  // ⚠️ `_self`, SO THE OWNER LEAVES AND COMES BACK. The console already expects
  // that shape — PayU's form POST navigated away too — and a modal would put a
  // payment inside a page that can be closed by a stray click.
  const result = await cashfree.checkout({
    paymentSessionId: sessionId,
    redirectTarget: "_self",
    mode: resolved,
  });
  if (result?.error?.message) throw new Error(result.error.message);
}

/**
 * Open Cashfree's hosted subscription authorization page.
 *
 * ⚠️ **A MANDATE IS NOT AN ORDER, AND `checkout()` WILL NOT OPEN ONE.** The
 * session minted by `POST /pg/subscriptions` is a `subscription_session_id` and
 * only `subscriptionsCheckout` posts it to the right form — `/view/sessions/
 * checkout/subs` rather than `/view/sessions/checkout`.
 */
export async function openSubscriptionCheckout(
  sessionId: string,
  mode: CheckoutMode,
): Promise<void> {
  if (!sessionId) {
    throw new Error("The gateway returned no subscription session.");
  }
  const { cashfree, mode: resolved } = await gateway(mode);

  const result = await cashfree.subscriptionsCheckout({
    subsSessionId: sessionId,
    redirectTarget: "_self",
    mode: resolved,
  });
  if (result?.error?.message) throw new Error(result.error.message);
}
