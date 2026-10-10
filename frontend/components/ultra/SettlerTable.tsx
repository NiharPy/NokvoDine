"use client";

import { useEffect, useState } from "react";

import {
  ApiError,
  ultraBuildPayouts,
  ultraPayouts,
  ultraReleasePayout,
  ultraSettlements,
  ultraSettlementOrders,
  ultraSettle,
  type SettlementRow,
  type SettlementOrderRow,
  type SettleResult,
  type Payout,
  type PayoutsPage,
} from "@/lib/api";
import { formatPaise } from "@/lib/money";

/**
 * What NOKVO owes each restaurant, and the orders behind it.
 *
 * ⚠️ **THIS IS A PAYABLE, AND IT EXISTS BECAUSE NOBODY WAS LOOKING.**
 * `app/orders/settlements.py` says so itself: NOKVO collects the whole order
 * total while Easy Split is off, so "an order that is paid, cooked and never
 * transferred is invisible unless somebody looks", which it calls the weakest
 * part of the whole arrangement. The numbers existed over an API with no screen
 * on the other end.
 *
 * ⚠️ **SETTLING TAKES NAMED ORDER CODES, NEVER A BALANCE.** The server enforces
 * it and this screen must not paper over it: an order paid between the report
 * loading and the button being pressed would otherwise be marked as transferred
 * by a transfer that predates it. So the codes travel from the list you are
 * looking at, and anything the server did not settle comes back named.
 *
 * ⚠️ **AND PRESSING IT ASSERTS SOMETHING NOTHING HERE CAN CHECK.** No balance is
 * read and no bank is called — a person is saying a transfer happened, and the
 * audit row records who said it. The wording says that rather than implying the
 * button moves money.
 */
/** How a mode reads on screen. ⚠️ ONE MAPPING, so the per-mode summary and the
 *  order rows below it cannot call the same thing two names. */
const MODE_LABEL: Record<string, string> = {
  delivery: "Delivered",
  takeaway: "Collected",
  dine_in: "Dine-in",
};

const modeLabel = (mode: string) => MODE_LABEL[mode] ?? mode;

/**
 * Who actually bore NOKVO's fee across one restaurant's unsettled orders.
 *
 * ⚠️ **THREE ANSWERS, NOT TWO, AND THE THIRD IS THE ONE THAT CATCHES PEOPLE.**
 * `orders.fee_borne_by_restaurant` is frozen at placement, so an owner who
 * flipped the switch mid-week leaves ONE payable holding both arrangements.
 * Rendering a single label from the restaurant's current setting would describe
 * half the batch wrongly — which is the same mistake as reading a fee from a
 * constant instead of from the order.
 *
 * ⚠️ AND THE TWO CASES ARE NOT COSMETIC. The subtraction is identical either
 * way, but whose money it is differs: a diner-paid fee was collected by NOKVO
 * on its own behalf and never belonged to the kitchen, while a borne fee comes
 * out of the kitchen's own takings. That second one is what an owner rings up
 * about, so the screen must be able to say which it was.
 */
function bearer(row: SettlementRow): { label: string; detail: string | null } {
  const borne = row.fee_borne_paise;
  const diner = row.fee_from_diner_paise;
  if (borne > 0 && diner > 0) {
    return {
      label: "Split",
      detail: `${formatPaise(borne)} borne by the kitchen, ${formatPaise(diner)} paid by diners`,
    };
  }
  if (borne > 0) {
    return {
      label: "Borne by the kitchen",
      detail: "Diners were charged no fee, so this comes out of their own takings.",
    };
  }
  if (diner > 0) {
    return {
      label: "Paid by diners",
      detail: "Collected from the diner on NOKVO's behalf; the kitchen's revenue is untouched.",
    };
  }
  // ⚠️ ₹0 IS A REAL AND CORRECT ANSWER, NOT A MISSING ONE. §190 charges dine-in
  // once a sitting, so a second round genuinely owes nothing — and a blank
  // here reads as a bug in exactly the case that is working.
  return { label: "No fee", detail: "Nothing was charged on these orders." };
}

/** How late this payable is, in words. */
function age(iso: string | null): string | null {
  if (!iso) return null;
  const days = Math.floor((Date.now() - new Date(iso).getTime()) / 86_400_000);
  if (days <= 0) return "today";
  return days === 1 ? "1 day old" : `${days} days old`;
}

export default function SettlerTable() {
  const [rows, setRows] = useState<SettlementRow[] | null>(null);
  const [open, setOpen] = useState<number | null>(null);
  const [orders, setOrders] = useState<SettlementOrderRow[] | null>(null);
  const [picked, setPicked] = useState<Set<string>>(new Set());
  const [busy, setBusy] = useState(false);
  const [confirming, setConfirming] = useState(false);
  const [result, setResult] = useState<SettleResult | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [page, setPage] = useState<PayoutsPage | null>(null);
  const [releasing, setReleasing] = useState<number | null>(null);

  function fail(err: unknown, fallback: string) {
    setError(err instanceof ApiError ? err.message : fallback);
  }

  async function load() {
    try {
      setRows(await ultraSettlements());
    } catch (err) {
      fail(err, "Could not load what is owed.");
    }
  }

  useEffect(() => {
    let live = true;
    ultraSettlements()
      .then((r) => live && setRows(r))
      .catch((err) => live && fail(err, "Could not load what is owed."));
    ultraPayouts()
      .then((p) => live && setPage(p))
      .catch((err) => live && fail(err, "Could not load payouts."));
    return () => {
      live = false;
    };
  }, []);

  async function build() {
    setBusy(true);
    setError(null);
    try {
      setPage(await ultraBuildPayouts());
      await load();
    } catch (err) {
      fail(err, "Could not build payout batches.");
    } finally {
      setBusy(false);
    }
  }

  async function release(payout: Payout) {
    setBusy(true);
    setError(null);
    try {
      await ultraReleasePayout(payout.id);
      setPage(await ultraPayouts());
      await load();
    } catch (err) {
      // Verbatim: the gateway's own words are addressed to whoever has to fix
      // it, and a paraphrase loses which of three problems this is.
      fail(err, "That transfer did not go.");
    } finally {
      setBusy(false);
      setReleasing(null);
    }
  }

  async function expand(row: SettlementRow) {
    setError(null);
    setResult(null);
    setConfirming(false);
    if (open === row.restaurant_id) {
      setOpen(null);
      return;
    }
    setOpen(row.restaurant_id);
    setOrders(null);
    try {
      const list = await ultraSettlementOrders(row.restaurant_id);
      setOrders(list);
      // Everything shown starts selected: the common case is one transfer for
      // the whole outstanding balance, and the codes still travel explicitly.
      setPicked(new Set(list.map((o) => o.code)));
    } catch (err) {
      fail(err, "Could not load the orders behind that balance.");
    }
  }

  function toggle(code: string) {
    setPicked((prev) => {
      const next = new Set(prev);
      if (next.has(code)) next.delete(code);
      else next.add(code);
      return next;
    });
  }

  // ⚠️ ALL THREE SUMMED THE SAME WAY, FROM THE ROWS ON SCREEN. The ledger's
  // footer must be the sum of the lines above it and not a second calculation
  // — a total that disagrees with its own rows is what makes somebody stop
  // trusting the screen and go and count by hand.
  const chosen = (orders ?? []).filter((o) => picked.has(o.code));
  const selectedGross = chosen.reduce((sum, o) => sum + o.total_paise, 0);
  const selectedFees = chosen.reduce((sum, o) => sum + o.fee_paise, 0);
  const selectedPaise = chosen.reduce((sum, o) => sum + o.share_paise, 0);

  async function settle(restaurantId: number) {
    setBusy(true);
    setError(null);
    try {
      const outcome = await ultraSettle(restaurantId, [...picked]);
      setResult(outcome);
      setConfirming(false);
      await load();
      const list = await ultraSettlementOrders(restaurantId);
      setOrders(list);
      setPicked(new Set(list.map((o) => o.code)));
    } catch (err) {
      fail(err, "That did not record.");
    } finally {
      setBusy(false);
    }
  }

  if (rows === null) {
    return (
      <p className="text-sm text-neutral-500">
        {error ?? "Loading what is owed…"}
      </p>
    );
  }

  const total = rows.reduce((sum, r) => sum + r.owed_paise, 0);
  const grossTotal = rows.reduce((sum, r) => sum + r.gross_paise, 0);
  const feeTotal = rows.reduce((sum, r) => sum + r.fee_paise, 0);
  const orderTotal = rows.reduce((sum, r) => sum + r.orders, 0);
  // The two halves of `feeTotal`, summed from the rows for the same reason the
  // per-mode figures are: a footer that is a second calculation rather than the
  // sum of its lines is what makes somebody stop trusting the screen.
  const borneTotal = rows.reduce((sum, r) => sum + r.fee_borne_paise, 0);
  const dinerFeeTotal = rows.reduce((sum, r) => sum + r.fee_from_diner_paise, 0);

  //: The fee across the whole ledger, split by how the food was handed over.
  //:
  //: ⚠️ **SUMMED FROM THE ROWS, NEVER A RATE TIMES A COUNT.** §190 charges the
  //: dine-in ₹5 ONCE PER SITTING, so three rounds at one table are three orders
  //: and ₹5 — a column computed as orders × the rate would over-deduct a busy
  //: dining room several times a night. The server sends each order's own
  //: frozen charge; this only adds up what it sent.
  const byMode = rows
    .flatMap((r) => r.by_mode)
    .reduce<Record<string, { orders: number; fee_paise: number; owed_paise: number }>>(
      (acc, m) => {
        const at = acc[m.mode] ?? { orders: 0, fee_paise: 0, owed_paise: 0 };
        acc[m.mode] = {
          orders: at.orders + m.orders,
          fee_paise: at.fee_paise + m.fee_paise,
          owed_paise: at.owed_paise + m.owed_paise,
        };
        return acc;
      },
      {},
    );
  const modes = Object.entries(byMode).sort((a, b) => b[1].fee_paise - a[1].fee_paise);

  const queued = (page?.payouts ?? []).filter((p) => p.status === "queued");
  const recent = (page?.payouts ?? []).filter((p) => p.status !== "queued").slice(0, 10);

  return (
    <div>
      {/* ⚠️ EVERYTHING IS AUTOMATED EXCEPT THIS. A loop builds these batches;
          a person releases one, and that click is the only thing between a
          wrong share calculation and every restaurant being paid it. */}
      <section className="mb-8 rounded-xl border border-black/10 p-4 dark:border-white/10">
        <div className="flex flex-wrap items-baseline justify-between gap-3">
          <h3 className="text-sm font-semibold uppercase tracking-wide text-neutral-500">
            Payouts
          </h3>
          <button
            onClick={build}
            disabled={busy}
            className="rounded-lg border border-black/15 px-3 py-1 text-sm transition hover:bg-black/5 disabled:opacity-50 dark:border-white/15 dark:hover:bg-white/5"
          >
            Build batches now
          </button>
        </div>

        {page && !page.gateway_configured && (
          <p className="mt-3 rounded-lg border border-amber-500/40 bg-amber-500/10 px-3 py-2 text-sm text-amber-800 dark:text-amber-300">
            Cashfree Payouts is not configured on this deployment, so nothing can
            be released. Batches still build, which is the report that must not
            go dark.
          </p>
        )}
        {page?.gateway_configured && !page.payouts_enabled && (
          <p className="mt-3 rounded-lg border border-amber-500/40 bg-amber-500/10 px-3 py-2 text-sm text-amber-800 dark:text-amber-300">
            PAYOUTS_ENABLED is off, so releases are refused.
          </p>
        )}

        {queued.length === 0 ? (
          <p className="mt-3 text-sm text-neutral-500">Nothing queued.</p>
        ) : (
          /* ⚠️ THE SAME MONEY APPEARS TWICE ON THIS PAGE, AND SAYING SO IS THE
             FIX. A queued batch is a PROPOSAL — nothing has been sent — so its
             orders are still owed and still on the ledger below. Either route
             closes the other: releasing stamps `split_at`, and settling by hand
             cancels the batch. Seeing one amount in two places with no
             explanation is what makes somebody do both. */
          <>
            <p className="mt-3 text-sm text-neutral-500">
              Nothing here has been sent. These orders are still on the ledger
              below — release a batch, or settle it by hand there and the batch
              is cancelled. Doing one closes the other.
            </p>
          <ul className="mt-3 space-y-2">
            {queued.map((p) => (
              <li
                key={p.id}
                className="flex flex-wrap items-center gap-3 rounded-lg bg-black/[0.02] px-3 py-2 text-sm dark:bg-white/[0.03]"
              >
                <span className="font-medium">{p.restaurant_name}</span>
                <span className="text-neutral-500">
                  {p.order_count} order{p.order_count === 1 ? "" : "s"}
                </span>
                <span className="ml-auto font-semibold tabular-nums">
                  {formatPaise(p.amount_paise)}
                </span>
                {releasing === p.id ? (
                  <>
                    <button
                      onClick={() => release(p)}
                      disabled={busy}
                      className="rounded-lg bg-neutral-900 px-3 py-1 text-sm text-white transition disabled:opacity-50 dark:bg-white dark:text-neutral-900"
                    >
                      Send {formatPaise(p.amount_paise)} — cannot be undone
                    </button>
                    <button
                      onClick={() => setReleasing(null)}
                      className="rounded-lg px-3 py-1 text-sm text-neutral-500 transition hover:bg-black/5 dark:hover:bg-white/5"
                    >
                      Cancel
                    </button>
                  </>
                ) : (
                  <button
                    onClick={() => setReleasing(p.id)}
                    disabled={busy}
                    className="rounded-lg border border-black/15 px-3 py-1 text-sm transition hover:bg-black/5 disabled:opacity-50 dark:border-white/15 dark:hover:bg-white/5"
                  >
                    Release
                  </button>
                )}
              </li>
            ))}
            </ul>
          </>
        )}

        {recent.length > 0 && (
          <ul className="mt-4 space-y-1 text-sm">
            {recent.map((p) => (
              <li key={p.id} className="flex flex-wrap items-center gap-3">
                <span className="text-neutral-500">{p.restaurant_name}</span>
                <span
                  className={
                    p.status === "paid"
                      ? "text-emerald-700 dark:text-emerald-300"
                      : p.status === "failed"
                        ? "text-red-700 dark:text-red-300"
                        : "text-neutral-500"
                  }
                >
                  {p.status}
                </span>
                <span className="ml-auto tabular-nums">
                  {formatPaise(p.amount_paise)}
                </span>
                {p.last_error && (
                  <span className="w-full text-xs text-red-700 dark:text-red-300">
                    {p.last_error}
                  </span>
                )}
              </li>
            ))}
          </ul>
        )}

        {page && page.absorbed_refund_orders > 0 && (
          /* ⚠️ THE COST OF "ABSORB IT", MADE VISIBLE. It is uncapped by
             decision; the one thing it must not also be is invisible. */
          <p className="mt-4 border-t border-black/10 pt-3 text-sm text-neutral-600 dark:border-white/10 dark:text-neutral-400">
            Absorbed refunds: {formatPaise(page.absorbed_refund_paise)} across{" "}
            {page.absorbed_refund_orders} order
            {page.absorbed_refund_orders === 1 ? "" : "s"} refunded after they
            were paid out.
          </p>
        )}
      </section>

      {/* ⚠️ THE SUBTRACTION IS SHOWN, NOT APPLIED SILENTLY. Gross minus NOKVO's
          per-order fee is the whole commercial arrangement, and a screen that
          prints only the answer is one nobody can reconcile against a bank
          statement or against a restaurant asking why they got less than the
          orders say. Three figures, one of which is the one to transfer.

          The fee column is a SUM of what each order actually took — ₹7.50 on a
          delivery, ₹5 on a collection since §187 — so it cannot be checked by
          multiplying the order count. */}
      <div className="mb-4">
        <div className="flex flex-wrap items-baseline gap-x-3 gap-y-1">
          <span className="text-sm text-neutral-500">To be settled across all restaurants</span>
          <span className="text-xl font-semibold tabular-nums">{formatPaise(total)}</span>
          <span className="text-sm text-neutral-500">
            {rows.length === 0
              ? "nothing owed"
              : `${rows.length} restaurant${rows.length === 1 ? "" : "s"}`}
          </span>
        </div>
        {rows.length > 0 && (
          <>
            {/* ⚠️ **THE FORMULA, SPELLED OUT, BECAUSE IT IS THE WHOLE
                ARRANGEMENT (§218).** Order amount less the platform fee that
                applied equals the transfer — one rule for delivery, collection
                and dine-in alike, differing only in what the fee is. A screen
                that prints the answer alone is one nobody can reconcile
                against a bank statement or against a restaurant asking why
                they got less than their orders say. */}
            <p className="mt-1 text-sm text-neutral-500 tabular-nums">
              {formatPaise(grossTotal)} in orders − {formatPaise(feeTotal)}{" "}
              platform fee = {formatPaise(total)} across {orderTotal} order
              {orderTotal === 1 ? "" : "s"}
            </p>
            {/* Who bore the fee, across the whole ledger. Summed from the rows
                so it reconciles against the fee above rather than being a
                second opinion about it. */}
            <p className="mt-0.5 text-xs text-neutral-500 tabular-nums">
              {formatPaise(borneTotal)} borne by kitchens ·{" "}
              {formatPaise(dinerFeeTotal)} paid by diners
            </p>
          </>
        )}
      </div>

      {/* ⚠️ **WHERE THE FEE CAME FROM, BECAUSE ONE TOTAL CANNOT BE CHECKED.**
          "NOKVO fee: ₹412.50" is a number somebody has to trust; split by mode
          it can be reconciled against the order counts beside it — which is the
          same argument `owed_by_restaurant` makes for returning gross and fee
          rather than only the answer.

          ⚠️ AND THE ORDER COUNT PER MODE IS DELIBERATELY SHOWN NEXT TO THE FEE,
          so the dine-in line reads "3 orders · ₹5" and the once-per-sitting
          rule is visible in the data rather than only in §190. */}
      {modes.length > 0 && (
        <div className="mb-4 flex flex-wrap gap-2">
          {modes.map(([mode, m]) => (
            <div
              key={mode}
              className="rounded-lg border border-black/10 px-3 py-2 text-xs dark:border-white/10"
            >
              <p className="font-medium">{modeLabel(mode)}</p>
              <p className="mt-0.5 text-neutral-500">
                {m.orders} {m.orders === 1 ? "order" : "orders"} ·{" "}
                <span className="tabular-nums">
                  −{formatPaise(m.fee_paise)}
                </span>{" "}
                fee
              </p>
              <p className="text-neutral-500 tabular-nums">
                {formatPaise(m.owed_paise)} to settle
              </p>
            </div>
          ))}
        </div>
      )}

      {rows.length === 0 ? (
        <p className="text-sm text-neutral-500">
          Every paid order has been settled.
        </p>
      ) : (
        <div className="overflow-x-auto">
          {/* ⚠️ **FOUR COLUMNS, AND THREE OF THEM ARE THE FORMULA (§218).** The
              row used to carry an order count and a date as columns of their
              own, which made a payable read like a report. What somebody doing
              this actually needs is: which restaurant, which account, and what
              the arithmetic was — order amount, less the platform fee that
              applied, equals the transfer. The count and the age are still
              here; they sit under the figures they qualify rather than
              competing with them. */}
          <table className="w-full min-w-[48rem] text-sm">
            <thead className="text-left text-neutral-500">
              <tr className="border-b border-black/10 dark:border-white/10">
                <th className="py-2 font-medium">Restaurant and account</th>
                <th className="py-2 text-right font-medium">Order amount</th>
                <th className="py-2 text-right font-medium">Platform fee</th>
                <th className="py-2 text-right font-medium">To be settled</th>
                <th className="py-2" />
              </tr>
            </thead>
            <tbody>
              {rows.map((row) => {
                const who = bearer(row);
                const late = age(row.oldest_paid_at);
                return (
                  <tr
                    key={row.restaurant_id}
                    className="border-b border-black/5 align-top dark:border-white/5"
                  >
                    <td className="py-3 pr-3">
                      <p className="font-medium">{row.restaurant_name}</p>
                      {/* ⚠️ **THE ACCOUNT, BECAUSE THIS IS THE SCREEN THE
                          TRANSFER IS MADE FROM.** An amount with no account
                          means opening a second page per restaurant and
                          matching them by name, which is how money reaches the
                          wrong kitchen. Monospace: these are read a character
                          at a time into a bank form. */}
                      {row.bank_account_number ? (
                        <>
                          <p className="mt-0.5 text-xs text-neutral-600 dark:text-neutral-400">
                            {row.bank_account_holder || "⚠ no account holder name"}
                          </p>
                          <p className="font-mono text-xs text-neutral-500">
                            {row.bank_account_number} · {row.bank_ifsc ?? "⚠ no IFSC"}
                          </p>
                        </>
                      ) : (
                        /* ⚠️ THE DEBT IS STILL SHOWN. Hiding a row with no
                           account would make the payable invisible, which
                           `settlements.py` calls the same as no report — and
                           the missing account is the thing to chase, not a
                           reason to stop counting. */
                        <p className="mt-0.5 text-xs text-amber-700 dark:text-amber-300">
                          No settlement account on file — nothing can be
                          transferred until Settings has one.
                        </p>
                      )}
                      {late && (
                        <p className="mt-0.5 text-xs text-neutral-500">
                          Oldest {late}
                        </p>
                      )}
                    </td>

                    <td className="py-3 pr-3 text-right">
                      <p className="tabular-nums">{formatPaise(row.gross_paise)}</p>
                      <p className="mt-0.5 text-xs text-neutral-500 tabular-nums">
                        {row.orders} order{row.orders === 1 ? "" : "s"}
                      </p>
                    </td>

                    {/* Negative, so the eye reads the row as arithmetic rather
                        than as three unrelated amounts. */}
                    <td className="py-3 pr-3 text-right">
                      <p className="tabular-nums text-neutral-600 dark:text-neutral-400">
                        −{formatPaise(row.fee_paise)}
                      </p>
                      <p
                        className="mt-0.5 text-xs text-neutral-500"
                        title={who.detail ?? undefined}
                      >
                        {who.label}
                      </p>
                      {/* Which fee applied — delivery, collection or dine-in.
                          The ₹ figures differ per mode since §187, and dine-in
                          is charged once a sitting (§190), so naming the modes
                          is what makes the deduction checkable. */}
                      {row.by_mode.length > 0 && (
                        <p className="mt-0.5 text-xs text-neutral-500">
                          {row.by_mode
                            .map((m) => `${modeLabel(m.mode)} ${formatPaise(m.fee_paise)}`)
                            .join(" · ")}
                        </p>
                      )}
                    </td>

                    <td className="py-3 pr-3 text-right font-semibold tabular-nums">
                      {formatPaise(row.owed_paise)}
                    </td>

                    <td className="py-3 text-right">
                      <button
                        onClick={() => expand(row)}
                        className="rounded-lg border border-black/15 px-3 py-1 text-sm transition hover:bg-black/5 dark:border-white/15 dark:hover:bg-white/5"
                      >
                        {open === row.restaurant_id ? "Close" : "Orders"}
                      </button>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}

      {open !== null && (
        <div className="mt-5 rounded-xl border border-black/10 p-4 dark:border-white/10">
          {orders === null ? (
            <p className="text-sm text-neutral-500">Loading orders…</p>
          ) : orders.length === 0 ? (
            <p className="text-sm text-neutral-500">Nothing outstanding here.</p>
          ) : (
            <>
              <p className="text-sm text-neutral-600 dark:text-neutral-400">
                Tick what a single bank transfer covered. Every line is one order:
                what the diner paid, NOKVO&apos;s charge on it, and what is left to
                settle — which is what to transfer, never what the diner paid.
              </p>

              {/* ⚠️ A LEDGER, NOT A PICK LIST. It used to show the net share
                  alone, which is the only figure needed to make a transfer and
                  the wrong one to ANSWER FOR: a restaurant asking why ₹466 of
                  orders became ₹458.50 could not be answered from this screen.
                  Each line now carries its own arithmetic, and the footer is
                  the sum of the lines that are ticked. */}
              <div className="mt-3 max-h-80 overflow-auto">
                <table className="w-full min-w-[34rem] text-sm">
                  <thead className="sticky top-0 bg-white text-left text-neutral-500 dark:bg-neutral-950">
                    <tr className="border-b border-black/10 dark:border-white/10">
                      <th className="py-1.5 font-medium">
                        <span className="sr-only">Include in this transfer</span>
                      </th>
                      <th className="py-1.5 font-medium">Order</th>
                      <th className="py-1.5 font-medium">Paid</th>
                      {/* ⚠️ A ₹0 FEE LOOKS LIKE A BUG WITHOUT THIS COLUMN.
                          Zero is correct on a second dine-in round — §190
                          charges once a sitting — and wrong on a delivery, and
                          nothing else on the row tells those apart. */}
                      <th className="py-1.5 font-medium">How</th>
                      <th className="py-1.5 text-right font-medium">Order total</th>
                      <th className="py-1.5 text-right font-medium">NOKVO fee</th>
                      <th className="py-1.5 text-right font-medium">To settle</th>
                    </tr>
                  </thead>
                  <tbody>
                    {orders.map((o) => (
                      <tr
                        key={o.code}
                        className="border-b border-black/5 last:border-0 dark:border-white/5"
                      >
                        <td className="py-1.5 pr-2">
                          <input
                            type="checkbox"
                            id={`code-${o.code}`}
                            checked={picked.has(o.code)}
                            onChange={() => toggle(o.code)}
                          />
                        </td>
                        <td className="py-1.5 pr-3">
                          <label htmlFor={`code-${o.code}`} className="font-mono">
                            {o.code}
                          </label>
                        </td>
                        <td className="py-1.5 pr-3 text-neutral-500">
                          {o.paid_at
                            ? new Date(o.paid_at).toLocaleDateString()
                            : "—"}
                        </td>
                        <td className="py-1.5 pr-3 text-neutral-500">
                          {modeLabel(o.mode)}
                        </td>
                        <td className="py-1.5 pr-3 text-right tabular-nums text-neutral-500">
                          {formatPaise(o.total_paise)}
                        </td>
                        <td className="py-1.5 pr-3 text-right tabular-nums text-neutral-500">
                          −{formatPaise(o.fee_paise)}
                        </td>
                        <td className="py-1.5 text-right font-medium tabular-nums">
                          {formatPaise(o.share_paise)}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                  <tfoot>
                    <tr className="border-t border-black/15 dark:border-white/15">
                      <td className="py-2" />
                      <td className="py-2 pr-3 text-neutral-500" colSpan={2}>
                        {picked.size} of {orders.length} selected
                      </td>
                      <td className="py-2 pr-3 text-right tabular-nums text-neutral-500">
                        {formatPaise(selectedGross)}
                      </td>
                      <td className="py-2 pr-3 text-right tabular-nums text-neutral-500">
                        −{formatPaise(selectedFees)}
                      </td>
                      <td className="py-2 text-right font-semibold tabular-nums">
                        {formatPaise(selectedPaise)}
                      </td>
                    </tr>
                  </tfoot>
                </table>
              </div>

              <div className="mt-4 flex flex-wrap items-center gap-3">
                <span className="text-sm">
                  To be settled:{" "}
                  <span className="font-semibold tabular-nums">
                    {formatPaise(selectedPaise)}
                  </span>
                </span>

                {confirming ? (
                  <>
                    <button
                      onClick={() => settle(open)}
                      disabled={busy || picked.size === 0}
                      className="rounded-lg bg-neutral-900 px-3 py-1.5 text-sm text-white transition disabled:opacity-50 dark:bg-white dark:text-neutral-900"
                    >
                      Yes — I have sent {formatPaise(selectedPaise)}
                    </button>
                    <button
                      onClick={() => setConfirming(false)}
                      className="rounded-lg px-3 py-1.5 text-sm text-neutral-500 transition hover:bg-black/5 dark:hover:bg-white/5"
                    >
                      Not yet
                    </button>
                  </>
                ) : (
                  <button
                    onClick={() => setConfirming(true)}
                    disabled={busy || picked.size === 0}
                    className="rounded-lg border border-black/15 px-3 py-1.5 text-sm transition hover:bg-black/5 disabled:opacity-50 dark:border-white/15 dark:hover:bg-white/5"
                  >
                    Record a transfer
                  </button>
                )}
              </div>

              {/* ⚠️ THE BUTTON RECORDS, IT DOES NOT PAY. Nothing here reads a
                  bank or moves money; a person is asserting a transfer happened
                  and the audit row is who asserted it. */}
              <p className="mt-2 text-xs text-neutral-500">
                This records a transfer you have already made. It does not move
                money, and nothing here can check that it happened.
              </p>
            </>
          )}

          {result && (
            <p className="mt-3 text-sm text-emerald-700 dark:text-emerald-300">
              Recorded {result.settled} order
              {result.settled === 1 ? "" : "s"} · {formatPaise(result.settled_paise)}
              {result.skipped.length > 0 && (
                <>
                  {" "}
                  {/* ⚠️ "IN A TRANSFER ALREADY SENT" IS THE NEW FOURTH REASON
                      AND THE ONLY ALARMING ONE. Naming three when there are
                      four is how somebody concludes the screen is broken and
                      transfers again. */}
                  — {result.skipped.length} skipped (already settled, refunded,
                  never accepted, or inside a transfer that has already gone):{" "}
                  {result.skipped.join(", ")}
                </>
              )}
            </p>
          )}
        </div>
      )}

      {error && (
        <p role="alert" className="mt-3 text-sm text-red-700 dark:text-red-300">
          {error}
        </p>
      )}
    </div>
  );
}
