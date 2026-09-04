"use client";

import { useState } from "react";

import { ApiError, connectRestaurantPartner } from "@/lib/api";

import { Fields, Hint, Text } from "./fields";

/**
 * Attaching the restaurant's own Pidge account, before the laptop closes.
 *
 * ⚠️ THE ACCOUNT AND THE MONEY ARE THE RESTAURANT'S, NOT NOKVO'S. README §73.1
 * weighed the alternative — one NOKVO-owned Pidge account funded by restaurants
 * through Razorpay — and rejected it precisely because the restaurant's money
 * would reach NOKVO's account first. So NOKVO stores credentials to BOOK with
 * and never touches the balance, and the owner tops the wallet up on Pidge's
 * own dashboard. Nothing here can do that for them: Pidge publishes no recharge
 * API at all.
 *
 * ⚠️ WHICH MEANS THIS SCREEN CANNOT FINISH THE JOB, AND SAYS SO. Connecting is
 * not funding. A restaurant that leaves with credentials attached and an empty
 * wallet still fails on its first order, because Pidge charges at the moment an
 * order is placed and refuses to book against nothing.
 *
 * ⚠️ THE PROBE RUNS SERVER-SIDE BEFORE ANYTHING IS STORED (§73.4), so a typo is
 * a 400 with nothing written rather than a connected-looking row that quietly
 * never books. The password is write-only and is never read back.
 */
export default function PidgeConnect({
  restaurantId,
  coverage,
}: {
  restaurantId: number;
  /** Prefilled from the location step — Google returned all of it alongside
   *  the coordinates, and Pidge's create-order refuses without city, state and
   *  pincode. */
  coverage: {
    latitude: number | null;
    longitude: number | null;
    radius_km: number | null;
    city: string;
    state: string;
    pincode: string;
  };
}) {
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [city, setCity] = useState(coverage.city);
  const [state, setState] = useState(coverage.state);
  const [pincode, setPincode] = useState(coverage.pincode);
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const [done, setDone] = useState(false);

  async function connect() {
    setProblem(null);
    if (!username.trim() || !password) {
      setProblem("Both the Pidge username and password are needed.");
      return;
    }
    setBusy(true);
    try {
      await connectRestaurantPartner(restaurantId, {
        username: username.trim(),
        password,
        latitude: coverage.latitude,
        longitude: coverage.longitude,
        radius_km: coverage.radius_km,
        city: city.trim() || null,
        state: state.trim() || null,
        pincode: pincode.trim() || null,
      });
      // ⚠️ THE PASSWORD IS DROPPED THE MOMENT IT IS ACCEPTED. It is already
      // encrypted server-side and nothing reads it back, so keeping it in this
      // component's state would only leave it in a browser on a rep's laptop.
      setPassword("");
      setDone(true);
    } catch (err) {
      setProblem(
        err instanceof ApiError
          ? err.message
          : "Could not connect that Pidge account.",
      );
    } finally {
      setBusy(false);
    }
  }

  if (done) {
    return (
      <section className="rounded-xl border border-emerald-500/30 bg-emerald-500/5 p-5">
        <h2 className="text-sm font-semibold uppercase tracking-wide text-emerald-700 dark:text-emerald-300">
          Pidge account connected
        </h2>
        <p className="mt-3 text-sm text-neutral-700 dark:text-neutral-300">
          Credentials were accepted by Pidge and stored encrypted.{" "}
          <strong>They still cannot deliver until the wallet has money in
          it</strong> — Pidge charges when an order is placed and refuses to
          book against an empty balance. Ask the owner to top up from their own
          Pidge dashboard now, while you are here.
        </p>
      </section>
    );
  }

  return (
    <section className="rounded-xl border border-black/10 p-5 dark:border-white/10">
      <h2 className="text-sm font-semibold">Connect their Pidge account</h2>
      <p className="mt-1.5 max-w-prose text-sm text-neutral-600 dark:text-neutral-400">
        The account and the money are the restaurant&apos;s — NOKVO only stores
        the credentials to book with. Skip this and set it up later from the
        restaurant&apos;s Delivery page.
      </p>

      {problem && (
        <p
          role="alert"
          className="mt-4 rounded-lg border border-red-500/30 bg-red-500/10 px-3 py-2 text-sm text-red-700 dark:text-red-300"
        >
          {problem}
        </p>
      )}

      <div className="mt-4">
        <Fields>
          <Text
            label="Pidge username"
            value={username}
            onChange={setUsername}
            placeholder="orders@zaiqa.example"
          />
          <label className="block text-sm font-medium">
            Pidge password
            <input
              type="password"
              value={password}
              onChange={(event) => setPassword(event.target.value)}
              autoComplete="off"
              className="mt-1.5 w-full rounded-lg border border-black/15 bg-transparent px-3 py-2 text-sm outline-none transition focus:border-neutral-500 dark:border-white/15"
            />
            <Hint>
              Checked against Pidge before anything is saved, and never readable
              afterwards.
            </Hint>
          </label>
          <Text label="City" value={city} onChange={setCity} />
          <Text label="State" value={state} onChange={setState} />
          <Text
            label="Pincode"
            value={pincode}
            onChange={setPincode}
            numeric
            hint="Pidge refuses to create an order without city, state and pincode. Prefilled from the location you picked."
          />
        </Fields>
      </div>

      <button
        type="button"
        onClick={connect}
        disabled={busy}
        className="mt-5 rounded-lg bg-neutral-900 px-4 py-2 text-sm font-medium text-white transition hover:bg-neutral-700 disabled:opacity-50 dark:bg-white dark:text-neutral-900 dark:hover:bg-neutral-200"
      >
        {busy ? "Checking with Pidge…" : "Connect"}
      </button>
    </section>
  );
}
