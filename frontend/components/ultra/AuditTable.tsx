"use client";

import { useEffect, useState } from "react";

import { ApiError, ultraAudit, type AuditRow } from "@/lib/api";

/**
 * What every staff member has done, including other superadmins.
 *
 * ⚠️ THE CROSS-STAFF VIEW IS ONE OF THE THREE THINGS THAT MAKE THIS TIER REAL.
 * A superadmin sees the log for a restaurant they are working on; only an
 * ultraadmin reads what OTHER STAFF did — the difference between operating the
 * platform and overseeing who operates it.
 */
export default function AuditTable() {
  const [rows, setRows] = useState<AuditRow[] | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    ultraAudit(150)
      .then(setRows)
      .catch((err) =>
        setError(
          err instanceof ApiError ? err.message : "Could not load activity.",
        ),
      );
  }, []);

  return (
    <div className="space-y-4">
      {error && <p className="text-sm text-red-600 dark:text-red-400">{error}</p>}

      <ul className="divide-y divide-black/5 text-sm dark:divide-white/5">
        {rows?.map((r) => (
          <li key={r.id} className="flex flex-wrap gap-x-3 gap-y-1 py-2.5">
            <time
              dateTime={r.created_at}
              className="w-40 shrink-0 text-xs text-neutral-500 tabular-nums"
            >
              {new Date(r.created_at).toLocaleString()}
            </time>
            <span className="font-medium">{r.actor_name}</span>
            <span className="text-neutral-600 dark:text-neutral-400">
              {r.action}
            </span>
            <span className="text-xs text-neutral-500">
              {r.target_type}
              {r.target_id !== null ? ` #${r.target_id}` : ""}
            </span>
            {r.detail && Object.keys(r.detail).length > 0 && (
              <code className="w-full truncate font-mono text-xs text-neutral-500">
                {JSON.stringify(r.detail)}
              </code>
            )}
          </li>
        ))}
      </ul>
      {rows?.length === 0 && (
        <p className="text-sm text-neutral-500">Nothing recorded yet.</p>
      )}
    </div>
  );
}
