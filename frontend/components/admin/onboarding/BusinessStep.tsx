"use client";

import ChipInput from "@/components/ChipInput";

import { previewSlug, type Draft } from "./draft";
import { Fields, Hint, Text } from "./fields";

/**
 * Who this business is, on paper and above the door.
 *
 * ⚠️ THE TWO NAMES ARE ASKED SEPARATELY AND SAY WHY. "NOKVO AI LLP" and "Spice
 * Route Kitchen" are one business, and only the first may appear on a tax
 * invoice. A single "name" field gets the trading name every time, and the
 * invoice then names a company that does not legally exist.
 */

/** Starting points, not a taxonomy — a kitchen may type anything. Spans three
 *  axes (what it cooks, when it serves, who it feeds) so it reads as something
 *  other than a second cuisine field. */
const TAG_SUGGESTIONS = [
  "biryani",
  "tiffin",
  "late-night",
  "pure-veg",
  "family",
  "budget",
  "desserts",
  "north-indian",
  "south-indian",
  "chinese",
];

export default function BusinessStep({
  draft,
  set,
}: {
  draft: Draft;
  set: <K extends keyof Draft>(key: K, value: Draft[K]) => void;
}) {
  return (
    <Fields>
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
        wide
        mono
        label="Address in links"
        value={draft.slug}
        onChange={(value) => set("slug", value)}
        placeholder={previewSlug(draft.name)}
        hint={
          <>
            Leave blank for{" "}
            <span className="font-mono">{previewSlug(draft.name)}</span>. This
            can&apos;t be changed later — it names the WhatsApp connection.
          </>
        }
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
        label="Business PAN"
        value={draft.business_pan}
        onChange={(value) => set("business_pan", value)}
        placeholder="AAACA0000A"
        hint="Ten characters off the card. A sole proprietor's personal PAN is the business's — that is normal here, not a mistake."
      />

      <Text
        mono
        upper
        label="GSTIN"
        value={draft.gstin}
        onChange={(value) => set("gstin", value)}
        placeholder="36AAAAA0000A1Z5"
        hint="Leave empty if they aren't registered — their diners then get order receipts instead of tax invoices, which is a supported case."
      />

      <div className="sm:col-span-2">
        <ChipInput
          label="How diners might search for this kitchen"
          values={draft.tags}
          onChange={(next) => set("tags", next)}
          placeholder="tiffin, then Enter"
          suggestions={TAG_SUGGESTIONS}
          max={12}
        />
        <Hint>
          Words in the restaurant&apos;s own language — what it cooks, when it
          opens, who it feeds. These are matched against what a diner types, so
          &ldquo;late-night&rdquo; finds a kitchen whose cuisine only says
          &ldquo;Hyderabadi&rdquo;.
        </Hint>
      </div>
    </Fields>
  );
}
