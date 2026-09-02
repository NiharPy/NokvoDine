import type { Metadata } from "next";

import TermsDocument from "@/components/TermsDocument";

export const metadata: Metadata = {
  title: "Restaurant Terms of Service · NOKVO Dine",
  description:
    "The agreement between NOKVO AI LLP and restaurants using NOKVO Dine.",
};

/**
 * The contract, readable by anyone.
 *
 * Deliberately public and un-gated. A restaurant is asked to accept this during
 * onboarding, and being able to read it beforehand — and to send it to their
 * lawyer — is the difference between an agreement and a formality.
 */
export default function TermsPage() {
  return <TermsDocument />;
}
