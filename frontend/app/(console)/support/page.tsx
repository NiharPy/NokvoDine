import type { Metadata } from "next";

import { EmptyState, PageHeader } from "@/components/PageHeader";

export const metadata: Metadata = { title: "Customer Support · NOKVO Dine" };

export default function SupportPage() {
  return (
    <>
      <PageHeader
        title="Customer Support"
        subtitle="Diner conversations, and handing one over to a human."
      />

      <EmptyState
        title="No conversations stored yet"
        needs={[
          "Message persistence — webhook.py currently routes messages and forgets them; nothing is written down",
          "A conversations table keyed on the diner's wa_id, with the agent's replies alongside",
          "A handover flag, so a human replying pauses the agent instead of talking over it",
          "Outbound replies are limited to WhatsApp's 24-hour customer service window",
        ]}
      >
        This page is wired up and routed, but the agent does not yet persist a
        single message. Support has to wait on the conversation store.
      </EmptyState>
    </>
  );
}
