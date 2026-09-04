import type { Metadata } from "next";

export const metadata: Metadata = {
  title: "Policies · NOKVO Dine",
  description:
    "Terms of service, privacy policies and data deletion policies for NOKVO Dine.",
};

/**
 * The room the policies sit in.
 *
 * ⚠️ DELIBERATELY PLAIN — NOT THE MARKETPLACE'S WARM SURFACE, AND NOT THE
 * LANDING PAGE'S MONOCHROME ONE. Both of those are selling something. A person
 * reaches these documents from a checkout tick, from a WhatsApp message about
 * their own data, or because a lawyer sent them, and in every one of those the
 * job is legibility. It inherits the root layout's Geist and nothing else.
 */
export default function LegalLayout({ children }: LayoutProps<"/legal">) {
  return <div className="min-h-dvh bg-background text-foreground">{children}</div>;
}
