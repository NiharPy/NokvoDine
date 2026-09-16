"use client";

import { useState } from "react";

import { PageHeader } from "@/components/PageHeader";
import AuditTable from "@/components/ultra/AuditTable";
import FeedbackTable from "@/components/ultra/FeedbackTable";
import LeadTable from "@/components/ultra/LeadTable";
import MessageTracker from "@/components/ultra/MessageTracker";
import SettlerTable from "@/components/ultra/SettlerTable";
import StaffTable from "@/components/ultra/StaffTable";
import TenantTable from "@/components/ultra/TenantTable";
import VoiceTracker from "@/components/ultra/VoiceTracker";
import { useAuth } from "@/components/AuthContext";
import { isUltraAdmin } from "@/lib/api";

/**
 * The UltraAdmin panel: who operates the platform, and what every tenant looks
 * like underneath.
 *
 * ⚠️ READ-MOSTLY BY DESIGN. Its only writes are creating a staff account,
 * taking one away, and opening an MFA window for somebody locked out.
 * Everything a RESTAURANT needs done is done in the superadmin console, so
 * there is one code path per operation rather than two that drift — and the
 * drift is the dangerous half, because the second copy is the one nobody tests.
 *
 * ⚠️ THE GATE HERE DECIDES WHAT TO DRAW, NOT WHAT IS ALLOWED. Same as
 * `AdminGate`: `/api/ultra/*` sits behind a router-level dependency that refuses
 * a superadmin outright, and a test walks the assembled app to prove no route
 * escaped it. Deleting this check would leak nothing; it would only show a
 * superadmin three tables of 403s.
 */
export default function UltraPage() {
  const { user } = useAuth();
  const [tab, setTab] = useState<
    | "staff"
    | "tenants"
    | "messages"
    | "voice"
    | "feedback"
    | "leads"
    | "settler"
    | "audit"
  >("staff");

  if (!isUltraAdmin(user.role)) {
    return (
      <>
        <PageHeader title="UltraAdmin" />
        <p className="max-w-prose text-sm text-neutral-600 dark:text-neutral-400">
          This area is for UltraAdmin accounts. Your account operates the
          platform; this decides who may.
        </p>
      </>
    );
  }

  const tabs = [
    { key: "staff" as const, label: "Staff" },
    { key: "tenants" as const, label: "Restaurants" },
    // ⚠️ WHAT META BILLED US FOR, NOT WHAT WE THINK WE SENT — see
    // `components/ultra/MessageTracker.tsx`. It reads across every tenant,
    // which is the same reason "Restaurants" and "Activity" live here.
    { key: "messages" as const, label: "Messages" },
    // ⚠️ IT ALSO CARRIES THE INBOUND QUEUE'S HEALTH, which is wider than voice
    // — turning voice on is what put every inbound message on that queue, and
    // `needs_review` had no surface anywhere in the product before this. See
    // `components/ultra/VoiceTracker.tsx`.
    { key: "voice" as const, label: "Voice" },
    { key: "feedback" as const, label: "Feedback" },
    { key: "leads" as const, label: "Leads" },
    // ⚠️ A PAYABLE, NOT A REPORT. While Easy Split is off NOKVO holds each
    // restaurant's share, and `app/orders/settlements.py` calls an unwatched
    // balance the weakest part of that arrangement. The numbers had an API and
    // no screen.
    { key: "settler" as const, label: "Settler" },
    { key: "audit" as const, label: "Activity" },
  ];

  return (
    <>
      <PageHeader
        title="UltraAdmin"
        subtitle="Who operates the platform, and how every restaurant is doing."
      />

      <div className="mb-6 flex gap-1 border-b border-black/10 dark:border-white/10">
        {tabs.map((t) => (
          <button
            key={t.key}
            onClick={() => setTab(t.key)}
            className={`-mb-px border-b-2 px-3 py-2 text-sm font-medium transition ${
              tab === t.key
                ? "border-neutral-900 dark:border-white"
                : "border-transparent text-neutral-500 hover:text-neutral-800 dark:hover:text-neutral-200"
            }`}
          >
            {t.label}
          </button>
        ))}
      </div>

      {tab === "staff" && <StaffTable />}
      {tab === "tenants" && <TenantTable />}
      {tab === "messages" && <MessageTracker />}
      {tab === "voice" && <VoiceTracker />}
      {tab === "feedback" && <FeedbackTable />}
      {tab === "leads" && <LeadTable />}
      {tab === "settler" && <SettlerTable />}
      {tab === "audit" && <AuditTable />}
    </>
  );
}
