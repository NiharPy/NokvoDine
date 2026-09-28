"use client";

import { useRouter } from "next/navigation";
import { useEffect, useRef, useState } from "react";

import DocumentUpload, {
  missingRequired,
} from "@/components/admin/DocumentUpload";
import EmbeddedSignup from "@/components/admin/EmbeddedSignup";
import PlanPicker from "@/components/admin/PlanPicker";
import { monthlyWithinBounds } from "@/lib/api";
import BusinessStep from "@/components/admin/onboarding/BusinessStep";
import Finished from "@/components/admin/onboarding/Finished";
import MoneyStep from "@/components/admin/onboarding/MoneyStep";
import PlaceStep from "@/components/admin/onboarding/PlaceStep";
import StepShell from "@/components/admin/onboarding/StepShell";
import Stepper from "@/components/admin/onboarding/Stepper";
import {
  EMPTY_DRAFT,
  STEPS,
  draftToInput,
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
  const [trial, setTrial] = useState(false);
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
  useEffect(() => {
    if (loaded.current) return;
    loaded.current = true;
    const saved = persist.load();
    if (!saved) return;
    /* eslint-disable react-hooks/set-state-in-effect -- one-shot restore from
       sessionStorage at mount; see the comment above. */
    setDraft(saved.draft);
    setPlan(saved.plan);
    setMonthlyPaise(saved.monthlyPaise);
    setStaged(saved.staged);
    setStagedAt(saved.stagedAt);
    setStep(saved.step);
    setFurthest(saved.step);
    setRestored(true);
    /* eslint-enable react-hooks/set-state-in-effect */
  }, []);

  // Mirrored on every change. Skipped until the restore has run, so an empty
  // first render cannot overwrite a draft that is about to be loaded.
  useEffect(() => {
    if (!loaded.current || done) return;
    persist.save({ draft, plan, monthlyPaise, staged, stagedAt, step });
  }, [draft, plan, monthlyPaise, staged, stagedAt, step, done]);

  const set = <K extends keyof Draft>(key: K, value: Draft[K]) => {
    setRestored(false);
    setDraft((previous) => ({ ...previous, [key]: value }));
  };

  const index = STEPS.findIndex((entry) => entry.id === step);

  function go(next: StepId) {
    setProblem(null);
    setRestored(false);
    setStep(next);
    const nextIndex = STEPS.findIndex((entry) => entry.id === next);
    if (nextIndex > STEPS.findIndex((entry) => entry.id === furthest)) {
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
    go(STEPS[index + 1].id);
  }

  function back() {
    go(STEPS[index - 1].id);
  }

  /** Everything the server checks before it calls Meta, checked here first. */
  const missing = missingRequired(draft.business_type, staged);
  // ⚠️ **THE PRICE IS PART OF READINESS, NOT ONLY OF THE STEP.** The popup is
  // single-use — completing it with a field missing spends it — and this gate is
  // what the whole wizard exists to satisfy. A step somebody navigated past by
  // the rail must not leave an unpriced restaurant one click from being created.
  const priced = monthlyPaise !== null && monthlyWithinBounds(monthlyPaise);
  const ready =
    Boolean(draft.name.trim()) &&
    Boolean(plan) &&
    priced &&
    missing.length === 0;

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
          <button
            onClick={startAnother}
            className="underline underline-offset-4"
          >
            Start over
          </button>
        </p>
      )}

      <Stepper current={step} furthest={furthest} onJump={go} />

      {step === "business" && (
        <StepShell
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
          step={step}
          subtitle="Who carries the food. Order timers and search tuning can be changed later."
          problem={problem}
          onBack={back}
          onNext={next}
        >
          <MoneyStep draft={draft} set={set} />
        </StepShell>
      )}

      {step === "plan" && (
        <StepShell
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
            trial={trial}
            onTrialChange={setTrial}
          />
        </StepShell>
      )}

      {step === "documents" && (
        <StepShell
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
          step={step}
          subtitle={
            trial
              ? "No payment today. The restaurant opens on a 7-day trial, and the owner pays when it ends."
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
          nextLabel={created ? "Skip for now" : "Setting up…"}
        >
          <PayStep
            input={{
              restaurant: draftToInput(draft),
              plan_code: plan!,
              monthly_paise: monthlyPaise!,
              free_trial: trial,
              business_type: draft.business_type,
              documents: Object.values(staged).map((d) => d.handle),
            }}
            created={created}
            onCreated={setCreated}
          />
        </StepShell>
      )}

      {step === "connect" && (
        <StepShell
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
              {!plan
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
