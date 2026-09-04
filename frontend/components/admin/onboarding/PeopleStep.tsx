"use client";

import type { Draft } from "./draft";
import { Fields, Text } from "./fields";

/**
 * The humans, and the one picture.
 *
 * ⚠️ TWO PHONE NUMBERS, AND CONFLATING THEM IS EXPENSIVE. The shop's number is
 * a business line anyone at the counter answers, and discovery turns it into a
 * `wa.me` handoff. The owner's is the person who will sign in and see the
 * restaurant's revenue. A one-person kitchen genuinely uses the same digits for
 * both — which is exactly why they are asked separately rather than inferred,
 * because the ones that differ are the ones that matter.
 *
 * ⚠️ AND `owner_phone` IS COLLECTED NOW BECAUSE THE REP IS HERE NOW. Chasing
 * three hundred owners for a phone number afterwards costs more than the field
 * does. A wrong one means an owner who can never sign in.
 */
export default function PeopleStep({
  draft,
  set,
}: {
  draft: Draft;
  set: <K extends keyof Draft>(key: K, value: Draft[K]) => void;
}) {
  return (
    <Fields>
      <Text
        numeric
        label="Owner's personal WhatsApp number"
        value={draft.owner_phone}
        onChange={(value) => set("owner_phone", value)}
        placeholder="919000000001"
        hint="Digits only, with the country code and no “+”. The owner's own number, not the counter phone — this is where their sign-in code goes."
      />

      <Text
        numeric
        label="Shop's WhatsApp number"
        value={draft.whatsapp_phone}
        onChange={(value) => set("whatsapp_phone", value)}
        placeholder="919000000002"
        hint="The business line. Diners who find this kitchen through NOKVO Dine are handed off to it."
      />

      <Text
        label="Who answers a complaint"
        value={draft.support_name}
        onChange={(value) => set("support_name", value)}
        placeholder="Asha Reddy"
      />

      <Text
        label="Their email"
        value={draft.support_email}
        onChange={(value) => set("support_email", value)}
        placeholder="support@zaiqa.example"
        hint="Collected, but nothing is sent to it yet — there is no mail vendor on this deployment. Tickets appear on the restaurant's Customer Support page, and unanswered ones lower it in search after a day, so say that out loud."
      />

      <Text
        wide
        label="Cover photo URL"
        value={draft.cover_image_url}
        onChange={(value) => set("cover_image_url", value)}
        placeholder="https://…/storefront.jpg"
        hint="The picture this kitchen is shown by on NOKVO Dine. The room or the counter beats a plate of food. Leave it empty and the card falls back to a dish photo, then to a lettered cover — it never looks unfinished."
      />
    </Fields>
  );
}
