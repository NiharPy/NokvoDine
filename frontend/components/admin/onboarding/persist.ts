import type { StagedDocument } from "@/lib/api";

import {
  EMPTY_DRAFT,
  STEPS,
  type DeliveryMode,
  type Draft,
  type StepId,
} from "./draft";

/** The modes that exist today. ⚠️ A SAVED DRAFT CAN NAME ONE THAT DOES NOT.
 *  The delivery question used to offer `courier_actual`, `courier_flat` and
 *  `own_rider`, and then `pidge`; a rep who was mid-onboarding when any of
 *  those shipped has one of those strings in sessionStorage, and the spread
 *  below would carry it straight past the type system into a form that cannot
 *  be completed and gives no reason why. Restores fall back to the default
 *  instead, which is the safe direction.
 *
 *  ⚠️ IT IS DOWN TO ONE ENTRY (README §145) AND THE CHECK STILL EARNS ITS
 *  KEEP — more than before, in fact. Every draft saved before §145 names
 *  `pidge`, so this is now the line that repairs them, and the fallback it
 *  repairs them to is the only mode there is. */
const MODES: readonly DeliveryMode[] = ["in_house"];

/**
 * The half-finished onboarding, kept across a reload.
 *
 * ⚠️ THIS EXISTS BECAUSE THE SPLIT CREATED THE RISK. As one screen, losing the
 * form cost a minute of retyping. Across six, a rep can be twenty minutes and
 * three uploads into a visit — and NOTHING IS SAVED SERVER-SIDE until Meta
 * returns a code, deliberately, so that an abandoned popup leaves no
 * half-restaurant behind. That design is right and it means the browser is the
 * only place the work lives. A refresh on a restaurant's patchy wifi would
 * otherwise send the rep back to step one in front of the owner.
 *
 * ⚠️ sessionStorage, NOT localStorage. The draft dies with the tab, which is
 * what you want when the next thing that happens on this laptop is onboarding a
 * DIFFERENT restaurant — a stale draft silently seeding somebody else's details
 * is a worse failure than retyping. It also means one rep's tab cannot leave a
 * business's PAN sitting in another's browser profile.
 */
const KEY = "nokvo:onboard-draft:v1";

/** How long a `POST /documents/stage` handle lives — `app/kyc/staging.py:TTL`.
 *  Mirrored so a restored draft can drop handles that are already dead rather
 *  than presenting them as uploaded. */
const STAGING_TTL_MS = 2 * 60 * 60 * 1000;

export type Saved = {
  draft: Draft;
  plan: string | null;
  /** The agreed monthly price in paise, or null if the rep has not typed one
   *  yet. ⚠️ RESTORED, BECAUSE IT IS A NEGOTIATED NUMBER AND NOT A DEFAULT — a
   *  rep resuming a draft must not have to remember what was agreed, and the
   *  wizard refuses to advance without it either way. */
  monthlyPaise: number | null;
  staged: Record<string, StagedDocument>;
  /** When the documents were staged, so a restore can tell whether their
   *  handles have expired. */
  stagedAt: number | null;
  step: StepId;
};

export function save(state: Saved): void {
  try {
    sessionStorage.setItem(KEY, JSON.stringify({
      ...state,
      draft: { ...state.draft, bank_account_number: "", bank_ifsc: "", bank_account_holder: "" },
    }));
  } catch {
    // Private windows and quota refusals. The wizard still works in memory —
    // failing the save must never fail the visit.
  }
}

export function clear(): void {
  try {
    sessionStorage.removeItem(KEY);
  } catch {
    // As above.
  }
}

/**
 * What was left behind, or null.
 *
 * ⚠️ EXPIRED UPLOADS ARE DROPPED HERE RATHER THAN SENT. A stale handle is
 * refused by the server with "That upload has expired" — cheaply, before Meta
 * is called, so nothing is actually lost. But it is refused on the LAST step,
 * after the rep has walked the owner back to the laptop, and the screen would
 * until then have said "✓ Uploaded". Dropping them puts the re-upload back on
 * the documents step where it can be done calmly.
 */
export function load(): Saved | null {
  let raw: string | null = null;
  try {
    raw = sessionStorage.getItem(KEY);
  } catch {
    return null;
  }
  if (!raw) return null;

  try {
    const parsed = JSON.parse(raw) as Partial<Saved>;
    if (!parsed || typeof parsed !== "object" || !parsed.draft) return null;

    const fresh =
      parsed.stagedAt !== null &&
      parsed.stagedAt !== undefined &&
      Date.now() - parsed.stagedAt < STAGING_TTL_MS;
    const staged = fresh ? (parsed.staged ?? {}) : {};

    const known = STEPS.some((step) => step.id === parsed.step);

    // ⚠️ NEVER RESTORED PAST `documents`, AND THIS IS A CORRECTNESS RULE RATHER
    // THAN A COURTESY. Everything after that step depends on SERVER state the
    // draft does not carry: `pay` creates the restaurant and holds its id in
    // React state, and `connect` needs that id to exist. Restoring straight
    // onto `pay` would run the create again and leave a SECOND restaurant,
    // with a second slug and a second subscription, for one visit. Coming back
    // to `documents` costs the rep two clicks; the alternative costs a
    // duplicate nobody notices until billing.
    //
    // A rep who got as far as paying does not need this page anyway — the
    // restaurant exists, and its own console page is where it is finished.
    const WRITES = new Set<StepId>(["pay", "connect"]);

    // Sent back to the documents step when the uploads were dropped: landing
    // on "Connect WhatsApp" with nothing staged would be a dead end, and the
    // Meta popup must not be opened when the server is going to refuse.
    const step: StepId =
      !fresh && Object.keys(parsed.staged ?? {}).length
        ? "documents"
        : known && !WRITES.has(parsed.step as StepId)
          ? (parsed.step as StepId)
          : known
            ? "documents"
            : "business";

    const draft: Draft = { ...EMPTY_DRAFT, ...parsed.draft };
    draft.bank_account_number = "";
    draft.bank_ifsc = "";
    draft.bank_account_holder = "";
    if (!MODES.includes(draft.delivery_mode)) {
      draft.delivery_mode = EMPTY_DRAFT.delivery_mode;
    }

    return {
      // Spread over the empty draft so a saved shape from an older build is
      // completed rather than rejected — a missing key would otherwise render
      // an uncontrolled input and React would complain at the rep. A key that
      // is PRESENT but no longer valid needs the check above; the spread keeps
      // it, and only an explicit test drops it.
      draft,
      plan: parsed.plan ?? null,
      // A draft saved before the price was negotiable has no key here. `null`
      // sends the rep to an empty box they must fill, which is right: nobody
      // agreed a number in that session either.
      monthlyPaise:
        typeof parsed.monthlyPaise === "number" ? parsed.monthlyPaise : null,
      staged,
      stagedAt: fresh ? (parsed.stagedAt ?? null) : null,
      step,
    };
  } catch {
    return null;
  }
}
