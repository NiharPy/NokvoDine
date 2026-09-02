"use client";

import { useEffect, useState } from "react";

import { ApiError, ultraTenants, type Tenant } from "@/lib/api";

/**
 * Every restaurant, with the facts that decide whether it should be trading.
 *
 * ⚠️ THE COMPLIANCE COLUMNS ARE ON THE ROW, NOT BEHIND A CLICK. "Serving with
 * unverified documents" and "serving without an accepted agreement" are the two
 * states somebody needs to FIND, and a list that hides them is a list nobody
 * uses to find them.
 */
export default function TenantTable() {
  const [rows, setRows] = useState<Tenant[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [onlyProblems, setOnlyProblems] = useState(false);

  useEffect(() => {
    ultraTenants()
      .then(setRows)
      .catch((err) =>
        setError(
          err instanceof ApiError ? err.message : "Could not load restaurants.",
        ),
      );
  }, []);

  // A restaurant is a problem if it is TRADING without the things that permit
  // it to. One that is shut and incomplete is mid-onboarding, which is normal.
  const problem = (t: Tenant) =>
    t.accepts_orders && (!t.documents_verified || !t.terms_accepted);

  const shown = rows?.filter((t) => !onlyProblems || problem(t));

  return (
    <div className="space-y-4">
      {error && <p className="text-sm text-red-600 dark:text-red-400">{error}</p>}

      <label className="flex items-center gap-2 text-sm">
        <input
          type="checkbox"
          checked={onlyProblems}
          onChange={(e) => setOnlyProblems(e.target.checked)}
        />
        Only restaurants trading without verified documents or an accepted
        agreement
      </label>

      <div className="overflow-x-auto">
        <table className="w-full min-w-[52rem] text-sm">
          <thead className="text-left text-xs uppercase tracking-wide text-neutral-500">
            <tr>
              <th className="pb-2 pr-4 font-medium">Restaurant</th>
              <th className="pb-2 pr-4 font-medium">Plan</th>
              <th className="pb-2 pr-4 font-medium">Billing</th>
              <th className="pb-2 pr-4 font-medium">Documents</th>
              <th className="pb-2 pr-4 font-medium">Terms</th>
              <th className="pb-2 pr-4 font-medium">Orders 30d</th>
              <th className="pb-2 font-medium">Trading</th>
            </tr>
          </thead>
          <tbody>
            {shown?.map((t) => (
              <tr
                key={t.id}
                className={`border-t border-black/5 dark:border-white/5 ${
                  problem(t) ? "bg-red-500/5" : ""
                }`}
              >
                <td className="py-2.5 pr-4">
                  <a
                    href={`/admin/restaurants/${t.id}`}
                    className="font-medium underline underline-offset-2"
                  >
                    {t.name}
                  </a>
                  <span className="block text-xs text-neutral-500">
                    {t.slug}
                  </span>
                </td>
                <td className="py-2.5 pr-4 text-neutral-600 dark:text-neutral-400">
                  {t.plan_code ?? "—"}
                </td>
                <td className="py-2.5 pr-4">
                  {t.subscription_status ? (
                    <>
                      <Pill status={t.subscription_status} />
                      <span className="ml-1.5 text-xs text-neutral-500 tabular-nums">
                        {t.charges_collected} paid
                      </span>
                    </>
                  ) : (
                    "—"
                  )}
                </td>
                <td className="py-2.5 pr-4">
                  <Tick ok={t.documents_verified} />
                </td>
                <td className="py-2.5 pr-4">
                  <Tick ok={t.terms_accepted} />
                </td>
                <td className="py-2.5 pr-4 tabular-nums">{t.orders_30d}</td>
                <td className="py-2.5">
                  {t.accepts_orders ? (
                    <span className="text-green-700 dark:text-green-400">
                      open
                    </span>
                  ) : (
                    <span className="text-neutral-500">shut</span>
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
        {shown?.length === 0 && (
          <p className="py-4 text-sm text-neutral-500">
            {onlyProblems ? "Nothing to worry about." : "No restaurants yet."}
          </p>
        )}
      </div>
    </div>
  );
}

function Tick({ ok }: { ok: boolean }) {
  return ok ? (
    <span className="text-green-700 dark:text-green-400">✓</span>
  ) : (
    <span className="text-red-600 dark:text-red-400">✗</span>
  );
}

/** Billing state, coloured by what it means for the restaurant rather than by
 *  what it means for us: `past_due` is amber because the kitchen keeps working,
 *  and `halted` is red because it will not. */
function Pill({ status }: { status: string }) {
  const tone: Record<string, string> = {
    active: "bg-green-100 text-green-900 dark:bg-green-900/40 dark:text-green-200",
    pending_mandate:
      "bg-sky-100 text-sky-900 dark:bg-sky-900/40 dark:text-sky-200",
    past_due:
      "bg-amber-100 text-amber-900 dark:bg-amber-900/40 dark:text-amber-200",
    halted: "bg-red-100 text-red-900 dark:bg-red-900/40 dark:text-red-200",
    cancelled: "bg-black/10 text-neutral-700 dark:bg-white/10 dark:text-neutral-300",
  };
  return (
    <span
      className={`rounded-full px-2 py-0.5 text-[11px] font-medium ${
        tone[status] ?? tone.cancelled
      }`}
    >
      {status.replace("_", " ")}
    </span>
  );
}
