/**
 * Types for `@cashfreepayments/cashfree-js`, which ships none.
 *
 * ⚠️ **ONLY WHAT WE CALL, NOT THE WHOLE SDK.** A `declare module '…'` with no
 * body would type the entire package as `any`, which silences the compiler and
 * buys nothing — the point of writing this by hand is that `checkout` is the
 * one call standing between an owner and a payment, so its shape should be
 * checked. Anything else the SDK offers is a compile error until somebody adds
 * it deliberately.
 *
 * The surface is from Cashfree's own integration docs; if they widen it, this
 * file is where the widening is recorded.
 */
declare module "@cashfreepayments/cashfree-js" {
  export interface CheckoutOptions {
    paymentSessionId: string;
    /** `_self` navigates this tab; `_modal` opens an overlay. */
    redirectTarget?: "_self" | "_blank" | "_top" | "_modal";
    returnUrl?: string;
  }

  export interface SubscriptionCheckoutOptions {
    subsSessionId: string;
    redirectTarget?: "_self" | "_blank" | "_top" | "_modal";
  }

  export interface CheckoutResult {
    error?: { message?: string };
    redirect?: boolean;
    paymentDetails?: { paymentMessage?: string };
  }

  export interface Cashfree {
    checkout(options: CheckoutOptions): Promise<CheckoutResult>;
    subscriptionsCheckout(
      options: SubscriptionCheckoutOptions,
    ): Promise<CheckoutResult>;
  }

  export function load(options: {
    mode: "sandbox" | "production";
  }): Promise<Cashfree | null>;
}
