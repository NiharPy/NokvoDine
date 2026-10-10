"use client";

import { useEffect, useState } from "react";

import { PageHeader } from "@/components/PageHeader";
import PlacesAutocomplete from "@/components/PlacesAutocomplete";
import PlanCard from "@/components/PlanCard";
import SettlementCard from "@/components/admin/SettlementCard";
import FeeCard from "@/components/console/FeeCard";
import HoursCard from "@/components/console/HoursCard";
import PhotosCard from "@/components/console/PhotosCard";
import {
  ApiError,
  getDeliverySettings,
  setDeliveryLocation,
  type DeliverySettings,
  getSettlementSettings,
  setSettlementSettings,
  type SettlementSettings,
  getPricing,
  type PricingSettings,
  getHours,
  type HoursSettings,
} from "@/lib/api";

/**
 * Where this kitchen delivers from, and how far.
 *
 * Both halves of the WhatsApp ordering "too far to deliver" check
 * (`app/chat/address.py`'s `too_far`), moved out of the staff-only admin
 * form — see `LocationIn`'s docstring in `app/schemas/courier.py` for why
 * they move together. Reuses `getDeliverySettings`/`GET /api/delivery`
 * rather than a new read endpoint: this IS delivery settings, just the half
 * that used to require a NOKVO staff member.
 *
 * Same conventions as the rest of this console: plain `useState`/`useEffect`,
 * no optimistic updates.
 */

const errorMessage = (err: unknown, fallback: string) =>
  err instanceof ApiError ? err.message : fallback;

export default function SettingsPage() {
  const [settings, setSettings] = useState<DeliverySettings | null>(null);
  const [radiusKm, setRadiusKm] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [saved, setSaved] = useState(false);
  const [busy, setBusy] = useState(false);
  const [settlement, setSettlement] = useState<SettlementSettings | null>(null);
  const [settlementError, setSettlementError] = useState<string | null>(null);
  const [settlementAttempt, setSettlementAttempt] = useState(0);
  const [pricing, setPricing] = useState<PricingSettings | null>(null);
  const [pricingError, setPricingError] = useState<string | null>(null);
  const [hours, setHoursState] = useState<HoursSettings | null>(null);
  const [hoursError, setHoursError] = useState<string | null>(null);

  useEffect(() => {
    let active = true;
    getPricing().then((next) => {
      if (active) setPricing(next);
    }).catch((err) => {
      if (active) setPricingError(errorMessage(err, "Could not load the platform fee setting."));
    });
    return () => { active = false; };
  }, []);

  useEffect(() => {
    let active = true;
    getHours().then((next) => {
      if (active) setHoursState(next);
    }).catch((err) => {
      if (active) setHoursError(errorMessage(err, "Could not load your opening hours."));
    });
    return () => { active = false; };
  }, []);

  useEffect(() => {
    let active = true;
    getSettlementSettings().then((next) => {
      if (active) setSettlement(next);
    }).catch((err) => {
      if (active) setSettlementError(errorMessage(err, "Could not load your settlement account."));
    });
    return () => { active = false; };
  }, [settlementAttempt]);

  useEffect(() => {
    let active = true;
    getDeliverySettings()
      .then((next) => {
        if (!active) return;
        setSettings(next);
        setRadiusKm(
          next.delivery_radius_km === null ? "" : String(next.delivery_radius_km),
        );
        setError(null);
      })
      .catch((err) => {
        if (!active) return;
        if (err instanceof ApiError && err.status === 409) return;
        setError(errorMessage(err, "Could not load your settings."));
      });
    return () => {
      active = false;
    };
  }, []);

  async function saveRadius() {
    const km = Number(radiusKm);
    if (radiusKm.trim() && (!Number.isFinite(km) || km <= 0 || km > 100)) {
      setError("Delivery radius is in kilometres, between 0 and 100.");
      return;
    }
    setBusy(true);
    setError(null);
    setSaved(false);
    try {
      const next = await setDeliveryLocation(
        radiusKm.trim() ? { delivery_radius_km: km } : {},
      );
      setSettings(next);
      setSaved(true);
    } catch (err) {
      setError(errorMessage(err, "Could not save the delivery radius."));
    } finally {
      setBusy(false);
    }
  }

  return (
    <>
      <PageHeader
        title="Settings"
        subtitle="Your hours and prep time, delivery area, photos, platform fee, settlement bank account and plan."
      />

      {error && (
        <p
          role="alert"
          className="mb-5 rounded-lg border border-red-500/30 bg-red-500/10 px-3 py-2 text-sm text-red-700 dark:text-red-300"
        >
          {error}
        </p>
      )}

      {!settings && !error && <p className="text-sm text-neutral-500">Loading…</p>}

      {settings && (
        <div className="max-w-md">
          <label className="text-sm">
            <span className="text-neutral-600 dark:text-neutral-400">
              Your location
            </span>
            <PlacesAutocomplete
              onSelect={async (details) => {
                setBusy(true);
                setError(null);
                setSaved(false);
                try {
                  // ⚠️ THE WHOLE PLACE, NOT JUST THE PIN. The picker returns
                  // city, state and pincode and this used to discard them —
                  // so a restaurant that had said where it is still had to
                  // type its address again to connect a courier, whose
                  // create-order refuses to book without them.
                  const next = await setDeliveryLocation({
                    latitude: details.latitude,
                    longitude: details.longitude,
                    pickup_address: details.formatted_address,
                    city: details.city ?? undefined,
                    state: details.state ?? undefined,
                    postal_code: details.pincode ?? undefined,
                  });
                  setSettings(next);
                  setSaved(true);
                } catch (err) {
                  setError(errorMessage(err, "Could not save your location."));
                } finally {
                  setBusy(false);
                }
              }}
            />
            <span className="mt-1.5 block text-xs text-neutral-500">
              {settings.pickup_address
                ? `Currently ${settings.pickup_address}.`
                : settings.latitude !== null && settings.longitude !== null
                  ? `Currently ${settings.latitude.toFixed(4)}, ${settings.longitude.toFixed(4)}. Re-pick it to store the full address — couriers need the city and pincode.`
                  : "Not set yet — deliveries can't be radius-checked until this is, and couriers can't collect."}
            </span>
          </label>

          <label className="mt-4 block text-sm">
            <span className="text-neutral-600 dark:text-neutral-400">
              Delivery radius (km)
            </span>
            <input
              value={radiusKm}
              onChange={(event) => setRadiusKm(event.target.value)}
              inputMode="decimal"
              placeholder="8"
              className="mt-1 w-full rounded-lg border border-black/15 bg-white px-3 py-2 text-sm tabular-nums dark:border-white/15 dark:bg-neutral-900"
            />
            <span className="mt-1.5 block text-xs text-neutral-500">
              Orders further than this are refused before you see them. Leave
              empty to deliver anywhere.
            </span>
          </label>

          <button
            onClick={saveRadius}
            disabled={busy}
            className="mt-4 rounded-lg bg-neutral-900 px-4 py-2 text-sm text-white transition hover:bg-neutral-700 disabled:cursor-not-allowed disabled:opacity-50 dark:bg-white dark:text-neutral-900 dark:hover:bg-neutral-200"
          >
            {busy ? "Saving…" : "Save"}
          </button>
          {saved && !busy && (
            <span className="ml-3 text-sm text-emerald-600 dark:text-emerald-400">
              Saved.
            </span>
          )}
        </div>
      )}
      {/* ⚠️ ABOVE THE DELIVERY AND FEE CARDS, BECAUSE IT IS THE ONE AN OWNER
          COMES HERE TO CHANGE. Hours move with the seasons and a festival; a
          settlement account is set once. §182's argument for putting the
          destructive control last, applied to ordering the useful ones. */}
      <div className="mt-8 max-w-xl">
        {hours ? (
          <HoursCard hours={hours} onChange={setHoursState} />
        ) : hoursError ? (
          <p role="alert" className="text-sm text-red-700 dark:text-red-300">
            {hoursError}
          </p>
        ) : (
          <p className="text-sm text-neutral-500">Loading your hours…</p>
        )}
      </div>
      {/* ⚠️ **AFTER THE HOURS AND BEFORE THE MONEY (§219).** It is the card an
          owner is most likely to come here for twice — a new sign, a repainted
          room, a festival menu photographed — where the fee and the settlement
          account are set once. It carries no state of its own: every
          `/api/photos` route answers with the whole set, so the card loads
          itself rather than adding a fourth fetch to this page. */}
      <div className="mt-8 max-w-xl">
        <PhotosCard />
      </div>
      <div className="mt-8 max-w-xl">
        {pricing ? (
          <FeeCard pricing={pricing} onChange={setPricing} />
        ) : pricingError ? (
          <p role="alert" className="text-sm text-red-700 dark:text-red-300">
            {pricingError}
          </p>
        ) : (
          <p className="text-sm text-neutral-500">Loading the platform fee…</p>
        )}
      </div>
      <div className="mt-8 max-w-xl">
        {settlement ? <SettlementCard restaurant={settlement} onSave={async (input) => {
          const updated = await setSettlementSettings(input);
          setSettlement(updated);
          return updated;
        }} /> : settlementError ? <div role="alert" className="text-sm text-red-700 dark:text-red-300">
          <p>{settlementError}</p>
          <button className="mt-2 underline" onClick={() => {
            setSettlementError(null);
            setSettlementAttempt(attempt => attempt + 1);
          }}>Retry loading bank details</button>
        </div> : <p className="text-sm text-neutral-500">Loading settlement account…</p>}
      </div>
      {/* ⚠️ LAST ON THE PAGE, DELIBERATELY. It is the only destructive control
          an owner has, and putting it above the settings they came here to
          change would make ending the business the first thing they scroll
          past. README §182. */}
      <div className="mt-8 max-w-xl">
        <PlanCard />
      </div>
    </>
  );
}
