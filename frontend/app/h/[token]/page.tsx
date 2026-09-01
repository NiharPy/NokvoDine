"use client";

import Link from "next/link";
import { use, useEffect, useState } from "react";

import {
  fetchHistory,
  LinkExpired,
  shortDate,
  type HistoryOrder,
} from "@/lib/dine/history";
import { formatPaise } from "@/lib/money";

/**
 * Every order this diner has placed, opened from the "My orders" button in the
 * NOKVO Dine bot.
 *
 * ⚠️ THE LINK THAT OPENED THIS IS THE WIDEST CREDENTIAL THE SYSTEM ISSUES —
 * every order across every restaurant, which is what somebody eats, when, where
 * they live and what they spend. `app/api/history.py` argues the bounds; what
 * this page owes that is restraint: nothing here is shareable, nothing is
 * bookmarkable past the hour, and the token is never rendered into the visible
 * page.
 *
 * ⚠️ AND IT IS CROSS-TENANT BY DESIGN, which almost nothing else here is. The
 * orders come from every restaurant the diner has used — that is the whole
 * point of a central bot — so the restaurant's name leads each card. A list
 * that showed only dishes would be an unreadable jumble of four kitchens.
 */
export default function HistoryPage({
  params,
}: {
  params: Promise<{ token: string }>;
}) {
  const { token } = use(params);
  const [orders, setOrders] = useState<HistoryOrder[] | null>(null);
  const [expired, setExpired] = useState(false);
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    const controller = new AbortController();
    fetchHistory(token, controller.signal)
      .then((data) => setOrders(data.orders))
      .catch((error) => {
        if (error instanceof DOMException && error.name === "AbortError") return;
        if (error instanceof LinkExpired) setExpired(true);
        else setFailed(true);
      });
    return () => controller.abort();
  }, [token]);

  if (expired) return <Expired />;
  if (failed) {
    return (
      <Frame>
        <p className="text-[15px] leading-relaxed text-dine-ink-2">
          Something went wrong loading your orders. Try again in a moment.
        </p>
      </Frame>
    );
  }
  if (orders === null) {
    return (
      <Frame>
        <p className="text-[15px] text-dine-ink-3">Loading your orders…</p>
      </Frame>
    );
  }

  return (
    <Frame>
      <header className="mb-7">
        <h1 className="dine-display text-[32px] leading-[1.1] text-dine-ink">
          Your orders
        </h1>
        <p className="mt-2 text-[14px] leading-relaxed text-dine-ink-2">
          {orders.length === 0
            ? "Nothing here yet — once you order through NOKVO Dine it shows up on this page."
            : "Newest first. Tap any order for its invoice."}
        </p>
      </header>

      <ul className="flex flex-col gap-3">
        {orders.map((order) => (
          <li key={order.code}>
            <OrderCard order={order} token={token} />
          </li>
        ))}
      </ul>

      {orders.length > 0 && (
        <p className="mt-8 text-[12.5px] leading-relaxed text-dine-ink-3">
          {/* Said here as well as in the WhatsApp message: somebody reading
              this page an hour later needs to know why it stopped working, and
              being told beforehand turns "broken" into "tap the button again". */}
          This page is private to you and the link stops working an hour after
          it was sent. Message NOKVO Dine for a fresh one whenever you need it.
        </p>
      )}
    </Frame>
  );
}

function OrderCard({
  order,
  token,
}: {
  order: HistoryOrder;
  token: string;
}) {
  const summary = order.lines
    .map((line) => (line.qty > 1 ? `${line.qty} × ${line.name}` : line.name))
    .join(", ");

  return (
    <Link
      href={`/h/${token}/document/${order.code}`}
      className="dine-focus block rounded-dine-card border border-dine-line bg-dine-surface p-4 transition-colors hover:border-dine-brand/60"
    >
      <div className="flex items-baseline gap-3">
        <h2 className="min-w-0 flex-1 truncate text-[15px] font-semibold text-dine-ink">
          {order.restaurant_name}
        </h2>
        <span className="shrink-0 text-[14px] font-medium tabular-nums text-dine-ink">
          {formatPaise(order.total_paise)}
        </span>
      </div>

      <p className="mt-1 line-clamp-2 text-[13px] leading-relaxed text-dine-ink-2">
        {summary}
      </p>

      <div className="mt-2.5 flex items-center gap-2 text-[12px] text-dine-ink-3">
        <span className="tabular-nums">{shortDate(order.placed_at)}</span>
        <span>·</span>
        <span className="font-mono">{order.code}</span>
        <span className="ml-auto font-medium text-dine-brand-dim">
          {/* ⚠️ THE WORD CHANGES WITH THE DOCUMENT. A receipt called an
              invoice is a claim this product is not entitled to make — see
              `app/invoicing/service.py`. */}
          {order.invoice_number ? "Invoice" : "Receipt"} →
        </span>
      </div>
    </Link>
  );
}

function Expired() {
  return (
    <Frame>
      <h1 className="dine-display text-[30px] leading-[1.1] text-dine-ink">
        This link has expired
      </h1>
      <p className="mt-3 text-[15px] leading-relaxed text-dine-ink-2">
        Your order history link is private to you and only works for an hour.
        Message NOKVO Dine on WhatsApp and tap{" "}
        <strong className="font-semibold text-dine-ink">My orders</strong> for a
        fresh one.
      </p>
    </Frame>
  );
}

function Frame({ children }: { children: React.ReactNode }) {
  return (
    <main className="mx-auto w-full max-w-[36rem] px-5 py-10">{children}</main>
  );
}
