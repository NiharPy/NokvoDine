"use client";

import PlacesAutocomplete from "@/components/PlacesAutocomplete";

import type { Draft } from "./draft";
import { Fields, Hint, Text, Time } from "./fields";

/**
 * Where the kitchen is and when it is open.
 *
 * ⚠️ THE OPENING TIMES ARE NEW HERE AND THEY ARE THE REASON THIS STEP EXISTS.
 * `restaurants.hours` is a SENTENCE — "11am – 11pm" — shown to a diner, and
 * nothing can read it. Until these two fields were asked for, every restaurant
 * onboarded with no machine-readable hours at all, and `app/orders/admission.py`
 * treated it as always open: an order at 3am was accepted without complaint.
 * The sentence stays, because it is what a diner should see; the clock times
 * are what decides whether the kitchen is taking orders.
 */
export default function PlaceStep({
  draft,
  set,
}: {
  draft: Draft;
  set: <K extends keyof Draft>(key: K, value: Draft[K]) => void;
}) {
  const located = Boolean(draft.latitude && draft.longitude);

  return (
    <Fields>
      <div className="sm:col-span-2">
        <label className="block text-sm font-medium">
          Where is it?
          <PlacesAutocomplete
            initialValue={draft.location_label}
            placeholder="Search for the restaurant"
            onSelect={(details) => {
              set("latitude", String(details.latitude));
              set("longitude", String(details.longitude));
              set("location_label", details.formatted_address);
              // Pidge's coverage fields, free of charge: the same response that
              // carries the coordinates carries these, and its create-order
              // refuses to book without them. See `Draft.city`.
              set("city", details.city ?? "");
              set("state", details.state ?? "");
              set("pincode", details.pincode ?? "");
            }}
          />
        </label>
        <Hint>
          {located ? (
            <>
              Set to <strong>{draft.location_label || "a picked place"}</strong>{" "}
              ({Number(draft.latitude).toFixed(4)},{" "}
              {Number(draft.longitude).toFixed(4)}). Distance to a diner is
              measured from here.
            </>
          ) : (
            "Not set. Without it this kitchen can never be found by “near me”, and a delivery radius has nothing to measure from."
          )}
        </Hint>
      </div>

      {/* ⚠️ BOTH OR NEITHER — the step's validation enforces it. One time alone
          cannot answer "is it open?", and half-configured hours look set while
          behaving exactly like unset ones. */}
      <Time
        label="Opens at"
        value={draft.opens_at}
        onChange={(value) => set("opens_at", value)}
        hint="Leave both empty and the kitchen is treated as always open."
      />
      <Time
        label="Closes at"
        value={draft.closes_at}
        onChange={(value) => set("closes_at", value)}
        hint="Past midnight is fine — 02:00 means it closes at 2am."
      />

      <Text
        wide
        label="Hours, as a diner should read them"
        value={draft.hours}
        onChange={(value) => set("hours", value)}
        placeholder="11am – 11pm, closed Tuesdays"
        hint="Shown in the chat. The clock above is what actually decides whether an order is accepted — this is the sentence that explains it, including anything the clock can't hold, like a weekly day off."
      />

      <Text
        label="Timezone"
        value={draft.timezone}
        onChange={(value) => set("timezone", value)}
        hint="Wrong here means orders accepted at 3am. Almost always Asia/Kolkata."
      />

      <Text
        numeric
        label="Prep time (minutes)"
        value={draft.prep_time_minutes}
        onChange={(value) => set("prep_time_minutes", value)}
        placeholder="30"
        hint="How long from accepting an order to it being ready. Defaults to 30."
      />

      <Text
        wide
        label="Delivery area, as a diner should read it"
        value={draft.delivery_area}
        onChange={(value) => set("delivery_area", value)}
        placeholder="Within 6 km of Banjara Hills"
      />

      <Text
        numeric
        label="Delivery radius (km)"
        value={draft.delivery_radius_km}
        onChange={(value) => set("delivery_radius_km", value)}
        placeholder="8"
        hint="Orders further out are refused before the kitchen sees them. Leave empty to deliver anywhere."
      />
    </Fields>
  );
}
