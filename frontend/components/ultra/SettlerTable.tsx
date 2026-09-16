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

  const selectedPaise = (orders ?? [])
    .filter((o) => picked.has(o.code))
    .reduce((sum, o) => sum + o.share_paise, 0);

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

      <div className="mb-4 flex flex-wrap items-baseline gap-x-3 gap-y-1">
        <span className="text-sm text-neutral-500">Outstanding across all restaurants</span>
        <span className="text-xl font-semibold tabular-nums">{formatPaise(total)}</span>
        <span className="text-sm text-neutral-500">
          {rows.length === 0
            ? "nothing owed"
            : `${rows.length} restaurant${rows.length === 1 ? "" : "s"}`}
        </span>
      </div>

      {rows.length === 0 ? (
        <p className="text-sm text-neutral-500">
          Every paid order has been settled.
        </p>
      ) : (
        <div className="overflow-x-auto">
          <table className="w-full min-w-[40rem] text-sm">
            <thead className="text-left text-neutral-500">
              <tr className="border-b border-black/10 dark:border-white/10">
                <th className="py-2 font-medium">Restaurant</th>
                <th className="py-2 font-medium">Orders</th>
                <th className="py-2 text-right font-medium">Owed</th>
                <th className="py-2 font-medium">Oldest</th>
                <th className="py-2" />
              </tr>
            </thead>
            <tbody>
              {rows.map((row) => (
                <tr
                  key={row.restaurant_id}
                  className="border-b border-black/5 align-top dark:border-white/5"
                >
                  <td className="py-2 pr-3">{row.restaurant_name}</td>
                  <td className="py-2 pr-3 tabular-nums">{row.orders}</td>
                  <td className="py-2 pr-3 text-right font-medium tabular-nums">
                    {formatPaise(row.owed_paise)}
                  </td>
                  <td className="py-2 pr-3 text-neutral-500">
                    {row.oldest_paid_at
                      ? new Date(row.oldest_paid_at).toLocaleDateString()
                      : "—"}
                  </td>
                  <td className="py-2 text-right">
                    <button
                      onClick={() => expand(row)}
                      className="rounded-lg border border-black/15 px-3 py-1 text-sm transition hover:bg-black/5 dark:border-white/15 dark:hover:bg-white/5"
                    >
                      {open === row.restaurant_id ? "Close" : "Orders"}
                    </button>
                  </td>
                </tr>
              ))}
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
                Tick what a single bank transfer covered. The share is the order
                total minus NOKVO&apos;s service charge — never what the diner paid.
              </p>

              <ul className="mt-3 max-h-72 space-y-1 overflow-y-auto">
                {orders.map((o) => (
                  <li key={o.code} className="flex items-center gap-3 text-sm">
                    <input
                      type="checkbox"
                      id={`code-${o.code}`}
                      checked={picked.has(o.code)}
                      onChange={() => toggle(o.code)}
                    />
                    <label htmlFor={`code-${o.code}`} className="font-mono">
                      {o.code}
                    </label>
                    <span className="text-neutral-500">
                      {o.paid_at ? new Date(o.paid_at).toLocaleDateString() : "—"}
                    </span>
                    <span className="ml-auto tabular-nums">
                      {formatPaise(o.share_paise)}
                    </span>
                  </li>
                ))}
              </ul>

              <div className="mt-4 flex flex-wrap items-center gap-3">
                <span className="text-sm">
                  {picked.size} selected ·{" "}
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
                  — {result.skipped.length} skipped (already settled, refunded or
                  never accepted): {result.skipped.join(", ")}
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
