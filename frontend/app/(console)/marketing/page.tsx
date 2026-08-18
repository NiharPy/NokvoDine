import type { Metadata } from "next";

import { EmptyState, PageHeader } from "@/components/PageHeader";

export const metadata: Metadata = { title: "Marketing · NOKVO Dine" };

export default function MarketingPage() {
  return (
    <>
      <PageHeader
        title="Marketing"
        subtitle="Campaigns to past diners over WhatsApp."
      />

      <EmptyState
        title="Blocked on App Review"
        needs={[
          "Advanced whatsapp_business_management — submitted 2026-08-16, still PENDING",
          "Message templates, which Meta must approve individually before any send",
          "An opt-in audience: STOP is already honoured, and marketing sends must respect it",
          "Campaign and delivery-receipt storage, so a send can be reported on",
        ]}
      >
        Sending marketing messages needs a permission NOKVO Dine does not have
        yet. Building the send path now would produce something that cannot be
        run or tested, so this page states the dependency instead.
      </EmptyState>
    </>
  );
}
