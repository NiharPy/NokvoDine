"use client";

import type { Draft } from "./draft";
import { Choice, Fields, Text } from "./fields";

/**
 * Who this business is, on paper and above the door.
 *
 * ⚠️ THE TWO NAMES ARE ASKED SEPARATELY AND SAY WHY. "NOKVO AI LLP" and "Spice
 * Route Kitchen" are one business, and only the first may appear on a tax
 * invoice. A single "name" field gets the trading name every time, and the
 * invoice then names a company that does not legally exist.
 */

export default function BusinessStep({
  draft,
  set,
}: {
  draft: Draft;
  set: <K extends keyof Draft>(key: K, value: Draft[K]) => void;
}) {
  return (
    <Fields>
      <Choice
        label="Business type"
        value={draft.business_type}
        onChange={(value) => set("business_type", value)}
        options={[
          {
            value: "company",
            title: "Company or LLP",
            detail:
              "Use this when the restaurant has an incorporated entity and entity PAN.",
          },
          {
            value: "sole_proprietor",
            title: "Sole proprietor",
            detail:
              "Use this when the proprietor's own PAN is the business PAN.",
          },
        ]}
      />

      <Text
        wide
        autoFocus
        label="Restaurant name"
        value={draft.name}
        onChange={(value) => set("name", value)}
        placeholder="Paradise Biryani, Secunderabad"
        hint="The name above the door — what a diner would search for."
      />

      <Text
        label="Cuisine"
        value={draft.cuisine}
        onChange={(value) => set("cuisine", value)}
        placeholder="Hyderabadi"
      />

      <Text
        label="Legal name"
        value={draft.legal_name}
        onChange={(value) => set("legal_name", value)}
        placeholder="Spice Route Foods LLP"
        hint="The name on the registration, which is often not the name above the door."
      />

      <Text
        wide
        label="Registered address"
        value={draft.registered_address}
        onChange={(value) => set("registered_address", value)}
        placeholder="12 Road No 1, Banjara Hills, Hyderabad 500034"
        hint="The address on the registration — not the delivery area, and not necessarily the kitchen."
      />

      {/* ⚠️ THE PAN NUMBER, NOT THE PAN CARD. The card is uploaded two steps
          from here and has always been compulsory; it is a scan, so nothing
          could ever read it. These ten characters are what can be matched
          against the GSTIN, queried, and put on a document. */}
      <Text
        mono
        upper
        label="Business PAN (required)"
        value={draft.business_pan}
        onChange={(value) => set("business_pan", value)}
        placeholder="AAACA0000A"
        hint="Required. Ten characters off the card — it is what the settlement account is registered against. A sole proprietor's personal PAN is the business's, which is normal here, not a mistake."
      />

      {/* ⚠️ ASKED, NOT COMPUTED, AND ASKED BEFORE THE GSTIN BOX FOR A REASON.
          NOKVO cannot see a restaurant's books, and the threshold is ₹20 lakh
          for a supply of services but ₹10 lakh in the special category states
          — a number derived here would be a guess dressed as a fact. What can
          be held is the answer somebody gave, and it is what decides whether
          the field below is optional or required. */}
      <Choice
        label="Annual turnover"
        value={draft.turnover_above_threshold}
        onChange={(value) => set("turnover_above_threshold", value)}
        options={[
          {
            value: "no",
            title: "Below the GST threshold",
            detail:
              "Under ₹20 lakh a year — ₹10 lakh in the special category states. A GSTIN is optional; their diners get order receipts.",
          },
          {
            value: "yes",
            title: "Above the GST threshold",
            detail:
              "They must be registered for GST, so a GSTIN is required below and their diners get tax invoices.",
          },
        ]}
      />

      <Text
        mono
        upper
        label={
          draft.turnover_above_threshold === "yes" ? "GSTIN (required)" : "GSTIN"
        }
        value={draft.gstin}
        onChange={(value) => set("gstin", value)}
        placeholder="36AAAAA0000A1Z5"
        hint={
          draft.turnover_above_threshold === "yes"
            ? "Required: they declared turnover above the threshold, so they are registered for GST."
            : "Leave empty if they aren't registered — their diners then get order receipts instead of tax invoices, which is a supported case."
        }
      />

      {/* ⚠️ REQUIRED SINCE §208. It is the only way the owner can ever sign in,
          and the hint says so rather than describing the format alone — a rep
          who reads "optional" here leaves an owner locked out of their own
          console, and nothing downstream reports it. */}
      <Text
        numeric
        label="Owner's personal WhatsApp number (required)"
        value={draft.owner_phone}
        onChange={(value) => set("owner_phone", value)}
        placeholder="919000000001"
        hint="Required. Digits only, with the country code and no “+”. This is the ONLY way they sign in to the console — their code is sent here, and there is no password and no email."
      />

      <Text
        label="Support contact"
        value={draft.support_name}
        onChange={(value) => set("support_name", value)}
        placeholder="Asha Reddy"
      />

      <Text
        label="Support email"
        value={draft.support_email}
        onChange={(value) => set("support_email", value)}
        placeholder="support@zaiqa.example"
        hint="Optional. Notifications and support follow-ups can use it after the restaurant exists."
      />
    </Fields>
  );
}
