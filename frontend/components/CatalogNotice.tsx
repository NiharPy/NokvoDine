"use client";

import { useEffect, useState } from "react";

import { ApiError, getCatalogState, type CatalogState } from "@/lib/api";

/**
 * "These dishes are not in your WhatsApp catalog, and here is why."
 *
 * Lives on the MENU page rather than the WhatsApp page because that is where
 * the fix is — the reason is almost always a missing photo, and the photo is
 * uploaded here. A notice on a different screen from its remedy is a notice
 * people learn to ignore.
 *
 * Renders NOTHING when there is no catalog or nothing is missing. A restaurant
 * that has not connected WhatsApp should never see catalog chrome at all.
 */
export default function CatalogNotice() {
  const [state, setState] = useState<CatalogState | null>(null);

  useEffect(() => {
    let active = true;
    getCatalogState()
      .then((s) => active && setState(s))
      .catch((err) => {
        // A 409 means the account is not linked to a restaurant yet, and 401
        // means the session lapsed. Neither is worth a red box on the menu
        // page — this is a secondary notice, not the page's job.
        if (err instanceof ApiError) return;
        throw err;
      });
    return () => {
      active = false;
    };
  }, []);

  if (!state?.connected || state.missing.length === 0) return null;

  return (
    <div className="mb-6 rounded-lg border border-amber-500/30 bg-amber-500/10 px-4 py-3 text-sm text-amber-800 dark:text-amber-200">
      <p className="font-medium">
        {state.missing.length} dish{state.missing.length === 1 ? "" : "es"} not in
        your WhatsApp catalog
      </p>
      <ul className="mt-2 space-y-1">
        {state.missing.map((dish) => (
          <li key={dish.retailer_id} className="flex flex-wrap gap-x-2">
            <span className="font-medium">{dish.name}</span>
            {dish.reason && <span className="opacity-80">— {dish.reason}</span>}
          </li>
        ))}
      </ul>
      <p className="mt-2 text-xs opacity-80">
        Diners can still order these by chatting; they just don&rsquo;t appear
        when browsing the catalog.
      </p>
    </div>
  );
}
