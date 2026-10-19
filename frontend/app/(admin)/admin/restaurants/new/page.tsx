"use client";

import { useRouter } from "next/navigation";
import { useEffect, useRef, useState } from "react";

import DocumentUpload, {
  missingRequired,
} from "@/components/admin/DocumentUpload";
import EmbeddedSignup from "@/components/admin/EmbeddedSignup";
import PlanPicker from "@/components/admin/PlanPicker";
import {
  deleteOnboardingDraft,
  getOnboardingDraft,
  monthlyWithinBounds,
  saveOnboardingDraft,
} from "@/lib/api";
import BusinessStep from "@/components/admin/onboarding/BusinessStep";
import Finished from "@/components/admin/onboarding/Finished";
import MoneyStep from "@/components/admin/onboarding/MoneyStep";
import PlaceStep from "@/components/admin/onboarding/PlaceStep";
import StepShell from "@/components/admin/onboarding/StepShell";
import Stepper from "@/components/admin/onboarding/Stepper";
import {
  EMPTY_DRAFT,
  draftToInput,
  stepsFor,
  validateStep,
  type Draft,
  type StepId,
} from "@/components/admin/onboarding/draft";
import * as persist from "@/components/admin/onboarding/persist";
import { PageHeader } from "@/components/PageHeader";
import PayStep from "@/components/admin/onboarding/PayStep";
import {
  ApiError,
  connectWhatsApp,
  type ConnectResult,
  type CreatedRestaurant,
  type StagedDocument,
} from "@/lib/api";

/**
 * Onboarding a restaurant: seven short steps, in one visit.
 *
 * ⚠️ NO LONGER ONE ATOMIC ACT, AND §124 TRADED THAT AWAY DELIBERATELY. This
 * used to write nothing until Meta returned a code on the last step, so an
 * abandoned popup left no half-restaurant behind — no row in the list looking
 * real, holding a slug, doing nothing.
 *
 * Payment is now a hard gate BEFORE the popup, and a payment needs something to
 * be paid for. So the first six steps are still held here and written nowhere,
 * and the PAY step creates the restaurant. What pays for the half-restaurant
 * that reintroduces: it is created shut, invisible to diners, and
 * `OnboardingReconciler` deletes it after a day if it never gets further.
 *
 * ⚠️ WHICH IS WHY THE DRAFT IS MIRRORED INTO sessionStorage. Holding twenty
 * minutes of a restaurant visit in React state alone was survivable as one
 * screen and is not as six — see `persist.ts`. The mirror is a convenience
 * for the rep; it is never the source of truth, and the server still sees a
 * single request.
 *
 * ⚠️ AND THE SIGNUP IS STILL LAST, FOR A REASON THAT COSTS MONEY. Meta's code
 * is single-use: completing the popup with a plan or a PAN card missing spends
 * it on a request the server will refuse, and the owner has to walk back
 * through the whole popup. Everything answerable without Meta is answered
 * first — which now includes the payment — and the popup is disabled until it
 * is.
 */
export default function NewRestaurantPage() {
  const router = useRouter();

  const [draft, setDraft] = useState<Draft>(EMPTY_DRAFT);
  const [plan, setPlan] = useState<string | null>(null);
  // ⚠️ THE NEGOTIATED MONTHLY PRICE, AND IT STARTS EMPTY RATHER THAN AT THE
  // CEILING. A box pre-filled with ₹7,500 is a box a rep can tab past, and the
  // restaurant is then signed up for a figure nobody said out loud. Same
  // reasoning as the delivery rate two steps earlier: make somebody answer.
  const [monthlyPaise, setMonthlyPaise] = useState<number | null>(null);
  // ⚠️ NOT PERSISTED WITH THE DRAFT, DELIBERATELY. A trial is a decision
  // made with the owner in the room; a rep resuming a week-old draft should
  // re-make it rather than inherit it from a session they have forgotten.
  const [trial, setTrialState] = useState(false);
  const [staged, setStaged] = useState<Record<string, StagedDocument>>({});
  const [stagedAt, setStagedAt] = useState<number | null>(null);
  const [step, setStep] = useState<StepId>("business");
  // The highest step reached, so the rail can offer a way back to any of them
  // without offering a way to skip ahead past a validation.
  const [furthest, setFurthest] = useState<StepId>("business");
  const [problem, setProblem] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [created, setCreated] = useState<CreatedRestaurant | null>(null);
  const [done, setDone] = useState<ConnectResult | null>(null);
  const [restored, setRestored] = useState(false);
  // ⚠️ **WHICH PARKED DRAFT THIS IS, OR null FOR ONE NOBODY HAS PARKED YET.**
  // Held so a second save OVERWRITES rather than multiplying: a rep who parks,
  // keeps typing and parks again means "update the thing I parked", and
  // `saveOnboardingDraft` without an id would leave four rows for one
  // restaurant with no way to tell which is current.
  const [draftId, setDraftId] = useState<number | null>(null);
  const [parking, setParking] = useState(false);
  const [parkedAt, setParkedAt] = useState<string | null>(null);

  // ⚠️ RESTORE IN AN EFFECT, NEVER IN `useState`'s INITIALISER. sessionStorage
  // does not exist while Next renders this on the server, and reading it during
  // the first client render would produce markup that disagrees with the
  // server's — a hydration mismatch, which React resolves by throwing the whole
  // tree away.
  //
  // The `set-state-in-effect` rule is suppressed rather than worked around, and
  // the rule's own message says why it does not apply: reading a draft out of
  // sessionStorage at mount IS "subscribe for updates from some external
  // system", performed once. The `loaded` ref makes it once — there is no
  // cascade to have, because nothing this writes can retrigger it. The
  // alternatives are worse: a lazy `useState` initialiser reading storage
  // renders different markup on the server and the client, which is a
  // hydration mismatch, and React answers one by discarding the tree.
  const loaded = useRef(false);

  /** Apply one restored shape. Shared by both sources — see `fromPayload`. */
  const apply = (saved: persist.Saved) => {
    setDraft(saved.draft);
    setPlan(saved.plan);
    setMonthlyPaise(saved.monthlyPaise);
    setStaged(saved.staged);
    setStagedAt(saved.stagedAt);
    setStep(saved.step);
    setFurthest(saved.step);
    // ⚠️ THE TRIAL COMES BACK WITH IT SINCE §217. §215 made the step graph
    // depend on it, so dropping it here would reopen a plan step for a sale
    // that is not one — see `persist.Saved.trial`.
    setTrialState(saved.trial);
    setRestored(true);
  };

  useEffect(() => {
    if (loaded.current) return;
    loaded.current = true;

    /* eslint-disable react-hooks/set-state-in-effect -- one-shot restore at
       mount; see the comment above. */
    // ⚠️ **A `?draft=` IN THE URL WINS OVER sessionStorage, AND THAT ORDER IS
    // THE POINT (§217).** The rep clicked Resume on a specific parked
    // onboarding; the tab's automatic mirror is whatever they happened to be
    // typing before, and letting it win would quietly open the wrong
    // restaurant under the right name.
    const parked = Number(
      new URLSearchParams(window.location.search).get("draft"),
    );
    if (Number.isInteger(parked) && parked > 0) {
      setDraftId(parked);
      void (async () => {
        try {
          const detail = await getOnboardingDraft(parked);
          const saved = persist.fromPayload(
            detail.payload as Partial<persist.Saved>,
          );
          if (saved) apply(saved);
        } catch (err) {
          // ⚠️ THE WIZARD STILL OPENS. A draft a colleague deleted, or a
          // network that dropped, must not leave the rep staring at an error
          // page with an owner beside them — they can start typing, and the
          // id is cleared so the first save parks a new draft rather than
          // 404ing against a row that is gone.
          setDraftId(null);
          setProblem(
            err instanceof ApiError
              ? err.message
              : "Could not open that saved draft. You can start a new one.",
          );
        }
      })();
      return;
    }

    const saved = persist.load();
    if (saved) apply(saved);
    /* eslint-enable react-hooks/set-state-in-effect */
  }, []);

  // Mirrored on every change. Skipped until the restore has run, so an empty
  // first render cannot overwrite a draft that is about to be loaded.
  //
  // ⚠️ THE TAB MIRROR IS STILL AUTOMATIC AND THE PARKED DRAFT IS NOT. This
  // runs on every keystroke; `park` below runs when a rep asks. Making the
  // server save automatic would turn every abandoned visit into a row
  // somebody has to tidy, and §217 chose an explicit act for that reason.
  useEffect(() => {
    if (!loaded.current || done) return;
    persist.save({ draft, plan, monthlyPaise, staged, stagedAt, step, trial });
  }, [draft, plan, monthlyPaise, staged, stagedAt, step, trial, done]);

  const set = <K extends keyof Draft>(key: K, value: Draft[K]) => {
    setRestored(false);
    setDraft((previous) => ({ ...previous, [key]: value }));
  };

  /**
   * Ticking the trial drops the plan and the price, not just the steps.
   *
   * ⚠️ **OTHERWISE A REP WHO JUMPED BACK CARRIES A DEAD SALE INTO THE
   * REQUEST.** The rail lets them revisit any visited step, so plan and price
   * can already be set when the trial is ticked on the money step — and
   * `RestaurantCreateIn` REFUSES a trial that names either, with a 422 on the
   * create step naming a field nothing on screen is asking for any more.
   *
   * ⚠️ AND IT MOVES THEM OFF A STEP THAT NO LONGER EXISTS. `step` may be
   * `"plan"` or `"pay"` when this fires; both vanish from the graph, leaving
   * the page rendering nothing at all.
   */
  function setTrial(on: boolean) {
    setTrialState(on);
    setProblem(null);
    setRestored(false);
    if (!on) return;
    setPlan(null);
    setMonthlyPaise(null);
    // ⚠️ **`furthest` TOO, NOT ONLY `step`.** The rail reads `furthest` to
    // decide which pips are reachable; left pointing at the now-absent plan
    // step its `findIndex` is -1, every pip computes as unreachable, and the
    // rep is looking at a rail where nothing — including the steps they have
    // already filled — can be clicked.
    if (step === "plan") setStep("money");
    if (furthest === "plan") setFurthest("money");
  }

  // ⚠️ **THE GRAPH, NOT A CONSTANT (§215).** A trial has no plan to choose and
  // nothing to collect, so `stepsFor` drops both of those steps and renames the
  // one that creates the restaurant. Every index, every "step N of M" and the
  // rail itself read this rather than `STEPS`.
  const steps = stepsFor(trial);
  const index = steps.findIndex((entry) => entry.id === step);

  function go(next: StepId) {
    setProblem(null);
    setRestored(false);
    setStep(next);
    const nextIndex = steps.findIndex((entry) => entry.id === next);
    if (nextIndex > steps.findIndex((entry) => entry.id === furthest)) {
      setFurthest(next);
    }
    // The rep is reading from the top of a new question; leaving them scrolled
    // to where the last step's buttons were makes a short step look empty.
    window.scrollTo({ top: 0 });
  }

  function next() {
    const refusal = validateStep(step, draft);
    if (refusal) {
      setProblem(refusal);
      return;
    }
    go(steps[index + 1].id);
  }

  function back() {
    go(steps[index - 1].id);
  }

  /** Everything the server checks before it calls Meta, checked here first. */
  const missing = missingRequired(draft.business_type, staged);
  // ⚠️ **THE PRICE IS PART OF READINESS, NOT ONLY OF THE STEP.** The popup is
  // single-use — completing it with a field missing spends it — and this gate is
  // what the whole wizard exists to satisfy. A step somebody navigated past by
  // the rail must not leave an unpriced restaurant one click from being created.
  const priced = monthlyPaise !== null && monthlyWithinBounds(monthlyPaise);
  // ⚠️ **A TRIAL IS READY WITHOUT EITHER OF THEM (§215).** The plan and the
  // price are agreed when it converts, so requiring them here would gate the
  // Meta popup on two answers the API now refuses to accept. What still gates
  // is the name, the documents, and the restaurant existing — the facts the
  // server checks before it calls Meta.
  const sold = trial || (Boolean(plan) && priced);
  const ready =
    Boolean(draft.name.trim()) && sold && missing.length === 0;

  async function onCode(
    code: string,
    hints: { waba_id?: string; phone_number_id?: string },
  ) {
    if (!created) return;
    setBusy(true);
    setProblem(null);
    try {
      const result = await connectWhatsApp(created.restaurant.id, {
        code,
        // Hints only. The server derives the real WABA from the token and
        // refuses one these name but the grant does not cover.
        waba_id: hints.waba_id,
        phone_number_id: hints.phone_number_id,
      });
      // ⚠️ CLEARED ONLY ONCE THE CONNECTION EXISTS. A draft dropped on any
      // earlier failure is a visit thrown away — and the restaurant itself is
      // already saved by this point, so the draft is all there is to lose.
      persist.clear();
      setDone(result);
    } catch (err) {
      setProblem(
        err instanceof ApiError
          ? err.message
          : "Could not connect this restaurant's WhatsApp.",
      );
    } finally {
      setBusy(false);
    }
  }

  /**
   * Park this onboarding server-side so it can be resumed anywhere.
   *
   * ⚠️ **EXPLICIT, AND THAT IS THE DESIGN RATHER THAN AN OMISSION (§217).** The
   * tab mirror above runs on every keystroke because losing a tab is an
   * accident; a row in `onboarding_drafts` is a rep saying "I am coming back to
   * this". Parking automatically would turn every abandoned visit into a row
   * somebody has to tidy up.
   *
   * ⚠️ AND IT SENDS THE SCRUBBED STATE, THE SAME ONE sessionStorage GETS. Bank
   * details have never left this browser and must not start now because the
   * destination changed — `persist.scrubbed` is the one place that strips them,
   * and the server strips them again.
   */
  async function park() {
    setParking(true);
    setProblem(null);
    try {
      const state = persist.scrubbed({
        draft, plan, monthlyPaise, staged, stagedAt, step, trial,
      });
      const row = await saveOnboardingDraft({
        ...(draftId === null ? {} : { id: draftId }),
        // Falls back to a placeholder so an early park is still findable in
        // the list — a row reading "" is one nobody can identify.
        name: draft.name.trim() || "Unnamed restaurant",
        step,
        payload: state as unknown as Record<string, unknown>,
      });
      setDraftId(row.id);
      setParkedAt(row.updated_at);
    } catch (err) {
      // ⚠️ A FAILED PARK MUST NOT LOSE THE VISIT. The tab mirror still holds
      // everything, so the rep can keep working and try again — the message
      // says what did not happen, not that anything was lost.
      setProblem(
        err instanceof ApiError
          ? `${err.message} Nothing was lost — this tab still has the draft.`
          : "Could not save this draft. Nothing was lost — this tab still has it.",
      );
    } finally {
      setParking(false);
    }
  }

  /**
   * The restaurant now exists, so the parked draft has been consumed.
   *
   * ⚠️ **DELETED AT CREATION, NOT AT CONNECTION, AND THE TWO DIFFER (§217).**
   * The browser mirror is cleared only once WhatsApp is connected, because
   * until then the draft is all the rep has if something fails. A PARKED draft
   * is the opposite: from the moment a restaurant exists, resuming it would run
   * the create again and leave a SECOND restaurant with a second slug and a
   * second subscription — the duplicate `persist.ts:WRITES` exists to prevent.
   * It is gone the instant it could cause one.
   *
   * ⚠️ AND A FAILED DELETE IS SWALLOWED. The restaurant is created and the rep
   * is mid-visit; a leftover row is tidy-up, not a reason to show them an error
   * at the moment the money is about to move. The route is idempotent, so the
   * drafts list can finish the job.
   */
  function onCreated(record: CreatedRestaurant) {
    setCreated(record);
    if (draftId === null) return;
    const consumed = draftId;
    setDraftId(null);
    setParkedAt(null);
    void deleteOnboardingDraft(consumed).catch(() => {});
  }

  function startAnother() {
    persist.clear();
    setDraft(EMPTY_DRAFT);
    setPlan(null);
    setMonthlyPaise(null);
    setStaged({});
    setStagedAt(null);
    setStep("business");
    setFurthest("business");
    setProblem(null);
    setCreated(null);
    setDone(null);
    // ⚠️ THE PARKED ROW IS NOT DELETED HERE, ONLY FORGOTTEN. "Start over" is
    // about this tab; silently destroying a row a colleague may be relying on
    // is a different act, and the drafts list is where it belongs.
    setDraftId(null);
    setParkedAt(null);
    window.scrollTo({ top: 0 });
  }

  if (done) {
    return (
      <Finished result={done} created={created} onAnother={startAnother} />
    );
  }

  return (
    <>
      <PageHeader
        title="Onboard a restaurant"
        subtitle="Nothing is saved until the payment step. The first month is charged there."
      />

      {restored && (
        <p className="mb-5 max-w-2xl rounded-lg border border-black/10 bg-black/[0.03] px-3 py-2 text-sm text-neutral-600 dark:border-white/10 dark:bg-white/5 dark:text-neutral-400">
          Picked up where you left off.{" "}
          {/* ⚠️ THE DOCUMENTS LINE IS NOT DECORATION (§217). A parked draft is
              routinely older than the two-hour staging TTL, so `fromPayload`
              has dropped its uploads and wound the step back — and a rep who
              is not told that reads "✓ Uploaded" nowhere and assumes the
              draft is broken. */}
          {staged && Object.keys(staged).length === 0 && (
            <>Any documents will need uploading again. </>
          )}
          <button
            onClick={startAnother}
            className="underline underline-offset-4"
          >
            Start over
          </button>
        </p>
      )}

      {/* ⚠️ **PARKING IS OFFERED BEFORE THE RESTAURANT EXISTS AND NOT AFTER
          (§217).** Once `created` is set there is a real row with a frozen
          slug, and a draft of it would be a second copy of something already
          saved — a rep who resumed it would create a duplicate. After that
          point the restaurant's own console page is where it is finished. */}
      {!created && (
        <div className="mb-5 flex max-w-2xl flex-wrap items-center gap-3">
          <button
            type="button"
            onClick={park}
            disabled={parking}
            className="rounded-lg border border-black/15 px-3 py-1.5 text-sm font-medium transition hover:bg-black/5 disabled:opacity-50 dark:border-white/15 dark:hover:bg-white/5"
          >
            {parking
              ? "Saving…"
              : draftId === null
                ? "Save as draft"
                : "Update saved draft"}
          </button>
          {parkedAt && !parking && (
            <span className="text-xs text-neutral-500">
              Saved. Resume it from the restaurants page on any machine.
            </span>
          )}
          {draftId !== null && !parkedAt && (
            <span className="text-xs text-neutral-500">
              Resumed from a saved draft.
            </span>
          )}
        </div>
      )}

      <Stepper steps={steps} current={step} furthest={furthest} onJump={go} />

      {step === "business" && (
        <StepShell
          steps={steps}
          step={step}
          subtitle="Who the restaurant is and who owns the console account."
          problem={problem}
          onBack={() => router.push("/admin/restaurants")}
          onNext={next}
        >
          <BusinessStep draft={draft} set={set} />
        </StepShell>
      )}

      {step === "place" && (
        <StepShell
          steps={steps}
          step={step}
          subtitle="Where the kitchen is, when it serves, and how far it delivers."
          problem={problem}
          onBack={back}
          onNext={next}
        >
          <PlaceStep draft={draft} set={set} />
        </StepShell>
      )}

      {step === "money" && (
        <StepShell
          steps={steps}
          step={step}
          subtitle="Who carries the food. Order timers and search tuning can be changed later."
          problem={problem}
          onBack={back}
          onNext={next}
        >
          <MoneyStep
            draft={draft}
            set={set}
            trial={trial}
            onTrialChange={setTrial}
          />
        </StepShell>
      )}

      {step === "plan" && (
        <StepShell
          steps={steps}
          step={step}
          subtitle="The term the owner is agreeing to. The first month is charged two steps from here."
          problem={problem}
          onBack={back}
          onNext={next}
          nextDisabled={!priced || !plan}
          nextLabel={
            !priced
              ? "Enter the monthly price"
              : plan
                ? "Continue"
                : "Choose a term"
          }
        >
          <PlanPicker
            value={plan}
            onChange={setPlan}
            monthlyPaise={monthlyPaise}
            onMonthlyChange={(paise) => setMonthlyPaise(paise)}
          />
        </StepShell>
      )}

      {step === "documents" && (
        <StepShell
          steps={steps}
          step={step}
          subtitle="Collected now, while the owner is here with their phone."
          problem={problem}
          onBack={back}
          onNext={next}
          nextDisabled={missing.length > 0}
          nextLabel={
            missing.length > 0 ? `Still needed: ${missing.join(", ")}` : "Continue"
          }
        >
          <DocumentUpload
            businessType={draft.business_type}
            staged={staged}
            onChange={(nextStaged) => {
              setStaged(nextStaged);
              setStagedAt(Date.now());
              setRestored(false);
            }}
          />
        </StepShell>
      )}

      {step === "pay" && (
        <StepShell
          steps={steps}
          step={step}
          subtitle={
            trial
              ? "No payment and no plan today. The restaurant is created and opens on a free trial until 1 January 2027; a plan is agreed when it converts."
              : "The first month, collected now. The owner enters their own card or UPI ID."
          }
          problem={problem}
          // ⚠️ NO WAY BACK ONCE THE RESTAURANT EXISTS. Every earlier step is a
          // question about a draft; this one has written a row with a frozen
          // slug, and re-answering "what is it called" would silently do
          // nothing. Corrections after this point are made on the restaurant's
          // own page.
          onBack={created ? undefined : back}
          onNext={next}
          nextDisabled={!created}
          nextLabel={
            created
              ? trial
                ? "Continue"
                : "Skip for now"
              : trial
                ? "Creating…"
                : "Setting up…"
          }
        >
          <PayStep
            input={{
              restaurant: draftToInput(draft),
              // ⚠️ **ABSENT ON A TRIAL, NOT NULL AND NOT A PLACEHOLDER
              // (§215).** `RestaurantCreateIn` refuses a trial that names
              // either — a plan a trial cannot honour was collected and thrown
              // away for a year (§214), and absence is what makes "no plan is
              // chosen here" true rather than merely documented. The `!`s
              // below are safe on the other path: `ready` gates this step on
              // both being set.
              ...(trial
                ? {}
                : { plan_code: plan!, monthly_paise: monthlyPaise! }),
              free_trial: trial,
              business_type: draft.business_type,
              documents: Object.values(staged).map((d) => d.handle),
            }}
            trial={trial}
            created={created}
            onCreated={onCreated}
          />
        </StepShell>
      )}

      {step === "connect" && (
        <StepShell
          steps={steps}
          step={step}
          subtitle={`Hand the laptop to the owner. They sign in to Facebook as themselves, and ${draft.name.trim() || "the restaurant"} goes live the moment they finish.`}
          problem={problem}
          onBack={busy ? undefined : back}
          footer={
            busy ? (
              <p className="mt-4 text-sm text-neutral-500">
                Connecting the number and creating the restaurant…
              </p>
            ) : null
          }
        >
          {/* ⚠️ DISABLED UNTIL THE REST IS DONE, AND THAT IS NOT POLITENESS.
              Meta's code is SINGLE-USE: letting the rep complete the popup with
              a plan or a PAN card missing spends it on a request the server
              will refuse, and the owner has to walk back through the whole
              popup. Reachable only because the rail allows jumping back. */}
          {(!ready || !created) && (
            <p className="mb-4 rounded-lg border border-amber-500/40 bg-amber-50 px-3 py-2 text-sm text-amber-900 dark:bg-amber-950/30 dark:text-amber-200">
              {/* ⚠️ THE TRIAL BRANCH COMES FIRST, BECAUSE `plan` IS ALWAYS
                  NULL ON ONE (§215). Without it, a trial that somehow reached
                  this step unready was told to "choose a plan first" — a step
                  that does not exist on its rail, about a field the API
                  refuses. The only thing a trial can still be missing here is
                  its documents or the restaurant itself. */}
              {trial
                ? missing.length > 0
                  ? `Still needed: ${missing.join(", ")}.`
                  : "Create the restaurant first — WhatsApp is connected to a restaurant, so one has to exist."
                : !plan
                  ? "Choose a plan first."
                  : missing.length > 0
                    ? `Still needed: ${missing.join(", ")}.`
                    : "Take the payment first — WhatsApp cannot be connected until the first month is collected."}{" "}
              The WhatsApp signup can only be used once, so finish that before
              starting it.
            </p>
          )}
          <EmbeddedSignup
            restaurantName={draft.name.trim() || "this restaurant"}
            onCode={onCode}
            disabled={busy || !ready || !created}
          />
        </StepShell>
      )}
    </>
  );
}
