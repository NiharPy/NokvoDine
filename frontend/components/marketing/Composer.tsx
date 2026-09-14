"use client";

import { useEffect, useRef, useState } from "react";

import { formatPaise } from "@/lib/money";
import {
  ApiError,
  marketingCreate,
  marketingEstimate,
  marketingFreeze,
  type MarketingEstimate,
  type MarketingEstimateInput,
  type MarketingReady,
  type MarketingSegment,
  type MarketingShape,
} from "@/lib/api";

/**
 * Compose a campaign, see what it costs, pay for it.
 *
 * ⚠️ THE PRICE SHOWN HERE IS A LIVE ESTIMATE AND THE PAGE SAYS SO. Diners opt
 * in and out; the number that gets CHARGED is fixed at the moment "Review and
 * pay" freezes the audience, and between the two it can move. Presenting the
 * estimate as final would make the payment screen look like it changed the
 * price on them.
 *
 * ⚠️ AND THE MESSAGE GOES IN A VARIABLE, NOT A TEMPLATE. Meta reviews marketing
 * templates by hand, so the wording around the owner's line is fixed and
 * pre-approved — `backend/app/marketing/templates.py` explains the trade. The
 * preview is what makes that honest rather than surprising.
 */

const SEGMENTS: { key: MarketingSegment; label: string; hint: string }[] = [
  { key: "everyone", label: "Everyone", hint: "Every diner who opted in" },
  { key: "lapsed", label: "Haven't ordered lately", hint: "Win them back" },
  { key: "regulars", label: "Regulars", hint: "Your most frequent diners" },
  { key: "big_spenders", label: "Big spenders", hint: "By lifetime spend" },
  { key: "ordered_dish", label: "Ordered a dish", hint: "By something they bought" },
];

export default function Composer({
  ready,
  onDone,
}: {
  ready: MarketingReady;
  onDone: () => void;
}) {
  const approved = ready.shapes.filter((s) => s.status === "APPROVED");
  const [shapeKey, setShapeKey] = useState(approved[0]?.key ?? "");
  const [message, setMessage] = useState("");
  const [segment, setSegment] = useState<MarketingSegment>("everyone");
  const [days, setDays] = useState(30);
  const [orders, setOrders] = useState(3);
  const [spend, setSpend] = useState(1000);
  const [dish, setDish] = useState("");
  const [estimate, setEstimate] = useState<MarketingEstimate | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [payment, setPayment] = useState<{
    action: string;
    fields: Record<string, string>;
  } | null>(null);
  const form = useRef<HTMLFormElement>(null);

  const shape = approved.find((s) => s.key === shapeKey);

  const filters = (): MarketingEstimateInput => ({
    segment,
    days,
    orders,
    spend_paise: spend * 100,
    dish,
  });

  // Re-estimate whenever the segment changes. Nothing is set synchronously —
  // the previous number stays on screen until the new one arrives, so the
  // figure never blinks to zero and back.
  useEffect(() => {
    let live = true;
    marketingEstimate({ segment, days, orders, spend_paise: spend * 100, dish })
      .then((body) => {
        if (live) setEstimate(body);
      })
      .catch(() => {
        if (live) setEstimate(null);
      });
    return () => {
      live = false;
    };
  }, [segment, days, orders, spend, dish]);

  async function reviewAndPay() {
    if (!shape || !message.trim()) return;
    setBusy(true);
    setProblem(null);
    try {
      const campaign = await marketingCreate({
        ...filters(),
        shape_key: shape.key,
        message: message.trim(),
      });
      const paid = await marketingFreeze(campaign.id);
      if (!paid.checkout_url) {
        // Covered entirely by credit from an earlier campaign — there is
        // nothing for PayU to take, and the backend has already marked it paid.
        onDone();
        return;
      }
      setPayment({ action: paid.checkout_url, fields: paid.fields });
    } catch (err) {
      setProblem(
        err instanceof ApiError ? err.message : "Could not price that campaign.",
      );
    } finally {
      setBusy(false);
    }
  }

  if (approved.length === 0) return null;

  return (
    <div className="space-y-6 rounded-xl border border-black/10 bg-white p-5 dark:border-white/10 dark:bg-neutral-900">
      {/* ---- what kind of message */}
      <div>
        <p className="text-sm font-medium">What are you sending?</p>
        <div className="mt-2 grid gap-2 sm:grid-cols-3">
          {approved.map((s) => (
            <ShapeButton
              key={s.key}
              shape={s}
              active={s.key === shapeKey}
              onPick={() => setShapeKey(s.key)}
            />
          ))}
        </div>
      </div>

      {/* ---- the one line they write */}
      {shape && (
        <div>
          <label className="text-sm font-medium" htmlFor="campaign-message">
            {shape.prompt}
          </label>
          <textarea
            id="campaign-message"
            value={message}
            onChange={(e) => setMessage(e.target.value)}
            rows={3}
            maxLength={600}
            placeholder={shape.example}
            className="mt-2 w-full rounded-lg border border-black/15 bg-transparent px-3 py-2 text-sm dark:border-white/15"
          />
          <p className="mt-1 text-xs text-neutral-500">
            {message.length}/600 · Your diners will see this inside the approved
            message below.
          </p>
        </div>
      )}

      {/* ---- who gets it */}
      <div>
        <p className="text-sm font-medium">Who gets it?</p>
        <div className="mt-2 flex flex-wrap gap-2">
          {SEGMENTS.map((s) => (
            <button
              key={s.key}
              onClick={() => setSegment(s.key)}
              title={s.hint}
              className={`rounded-full border px-3 py-1 text-sm transition ${
                segment === s.key
                  ? "border-neutral-900 bg-neutral-900 text-white dark:border-white dark:bg-white dark:text-neutral-900"
                  : "border-black/15 text-neutral-600 hover:border-black/30 dark:border-white/15 dark:text-neutral-400"
              }`}
            >
              {s.label}
            </button>
          ))}
        </div>
        <SegmentInput
          segment={segment}
          days={days}
          orders={orders}
          spend={spend}
          dish={dish}
          setDays={setDays}
          setOrders={setOrders}
          setSpend={setSpend}
          setDish={setDish}
        />
      </div>

      {/* ---- what it costs */}
      {estimate && <Estimate estimate={estimate} />}
      {problem && (
        <p className="text-sm text-red-600 dark:text-red-400">{problem}</p>
      )}

      {/* ⚠️ RENDERED EXACTLY AS THE SERVER RETURNED THEM. PayU's hash covers
          these values, so a reordered field or a trimmed string invalidates it
          — and PayU's refusal does not say which one was touched. */}
      {payment && (
        <form ref={form} method="POST" action={payment.action}>
          {Object.entries(payment.fields).map(([name, value]) => (
            <input key={name} type="hidden" name={name} value={value} />
          ))}
        </form>
      )}

      <div className="flex flex-wrap items-center gap-3">
        {payment ? (
          // ⚠️ POSTS ON A CLICK, NEVER ON MOUNT. An auto-submit navigates the
          // owner off the page before they have read the amount, and a
          // re-render would submit twice.
          <button
            type="button"
            onClick={() => form.current?.submit()}
            className="rounded-lg bg-neutral-900 px-4 py-2.5 text-sm font-medium text-white hover:bg-neutral-700 dark:bg-white dark:text-neutral-900"
          >
            Pay {formatPaise(Number(payment.fields.amount ?? 0) * 100)} and send
          </button>
        ) : (
          <button
            type="button"
            disabled={busy || !shape || !message.trim() || !estimate?.recipients}
            onClick={reviewAndPay}
            className="rounded-lg bg-neutral-900 px-4 py-2.5 text-sm font-medium text-white hover:bg-neutral-700 disabled:opacity-40 dark:bg-white dark:text-neutral-900"
          >
            {busy ? "Pricing…" : "Review and pay"}
          </button>
        )}
        <p className="text-xs text-neutral-500">
          Nothing is sent until the payment goes through.
        </p>
      </div>
    </div>
  );
}

function ShapeButton({
  shape,
  active,
  onPick,
}: {
  shape: MarketingShape;
  active: boolean;
  onPick: () => void;
}) {
  return (
    <button
      onClick={onPick}
      className={`rounded-lg border p-3 text-left transition ${
        active
          ? "border-neutral-900 dark:border-white"
          : "border-black/15 hover:border-black/30 dark:border-white/15"
      }`}
    >
      <span className="block text-sm font-medium">{shape.label}</span>
      <span className="mt-1 block text-xs leading-snug text-neutral-500">
        {shape.hint}
      </span>
    </button>
  );
}

function SegmentInput(props: {
  segment: MarketingSegment;
  days: number;
  orders: number;
  spend: number;
  dish: string;
  setDays: (n: number) => void;
  setOrders: (n: number) => void;
  setSpend: (n: number) => void;
  setDish: (s: string) => void;
}) {
  const box =
    "mt-2 w-40 rounded-lg border border-black/15 bg-transparent px-3 py-1.5 text-sm dark:border-white/15";

  if (props.segment === "lapsed") {
    return (
      <label className="block text-xs text-neutral-500">
        No order in the last…
        <input
          type="number"
          min={1}
          value={props.days}
          onChange={(e) => props.setDays(Number(e.target.value) || 1)}
          className={box}
        />{" "}
        days
      </label>
    );
  }
  if (props.segment === "regulars") {
    return (
      <label className="block text-xs text-neutral-500">
        At least this many orders
        <input
          type="number"
          min={1}
          value={props.orders}
          onChange={(e) => props.setOrders(Number(e.target.value) || 1)}
          className={box}
        />
      </label>
    );
  }
  if (props.segment === "big_spenders") {
    return (
      <label className="block text-xs text-neutral-500">
        Has spent at least (₹)
        <input
          type="number"
          min={0}
          value={props.spend}
          onChange={(e) => props.setSpend(Number(e.target.value) || 0)}
          className={box}
        />
      </label>
    );
  }
  if (props.segment === "ordered_dish") {
    return (
      <label className="block text-xs text-neutral-500">
        Ordered a dish containing
        <input
          value={props.dish}
          onChange={(e) => props.setDish(e.target.value)}
          placeholder="biryani"
          className={box}
        />
      </label>
    );
  }
  return null;
}

function Estimate({ estimate }: { estimate: MarketingEstimate }) {
  if (estimate.refused) {
    return (
      <p className="rounded-lg border border-amber-500/30 bg-amber-500/5 px-3 py-2 text-sm text-neutral-700 dark:text-neutral-300">
        {estimate.refused}
      </p>
    );
  }
  return (
    <div className="rounded-lg border border-black/10 px-4 py-3 dark:border-white/10">
      <div className="flex flex-wrap items-baseline gap-x-6 gap-y-1">
        <p className="text-sm">
          <span className="text-xl font-semibold tabular-nums">
            {estimate.recipients.toLocaleString()}
          </span>{" "}
          <span className="text-neutral-500">diners</span>
        </p>
        <p className="text-sm text-neutral-500">
          {formatPaise(estimate.price_paise_each)} each
        </p>
        {estimate.credit_paise > 0 && (
          <p className="text-sm text-neutral-500">
            less {formatPaise(estimate.credit_paise)} credit
          </p>
        )}
        <p className="ml-auto text-sm">
          <span className="text-xl font-semibold tabular-nums">
            {formatPaise(estimate.payable_paise)}
          </span>
        </p>
      </div>
      <p className="mt-2 text-xs leading-snug text-neutral-500">
        {estimate.label}. ⚠️ This is a live count — diners opt in and out, so the
        final figure is fixed when you press Review and pay.
      </p>
    </div>
  );
}
