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

/** Open Cashfree's hosted checkout in this tab. Resolves only on failure. */
export async function openCheckout(
  sessionId: string,
  mode: CheckoutMode,
): Promise<void> {
  const { load } = await import("@cashfreepayments/cashfree-js");
  const cashfree = await load({
    mode: mode === "production" ? "production" : "sandbox",
  });
  if (!cashfree) throw new Error("Could not load the payment gateway.");

  // ⚠️ `_self`, SO THE OWNER LEAVES AND COMES BACK. The console already expects
  // that shape — PayU's form POST navigated away too — and a modal would put a
  // payment inside a page that can be closed by a stray click.
  await cashfree.checkout({
    paymentSessionId: sessionId,
    redirectTarget: "_self",
  });
}

/** Open Cashfree's hosted subscription authorization page. */
export async function openSubscriptionCheckout(
  sessionId: string,
  mode: CheckoutMode,
): Promise<void> {
  const { load } = await import("@cashfreepayments/cashfree-js");
  const cashfree = await load({
    mode: mode === "production" ? "production" : "sandbox",
  });
  if (!cashfree) throw new Error("Could not load the payment gateway.");

  const result = await cashfree.subscriptionsCheckout({
    subsSessionId: sessionId,
    redirectTarget: "_self",
  });
  if (result?.error?.message) throw new Error(result.error.message);
}
