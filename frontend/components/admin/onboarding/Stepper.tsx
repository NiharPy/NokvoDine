"use client";

import type { Step, StepId } from "./draft";

/**
 * Where the rep is, and how much is left.
 *
 * ⚠️ THE WHOLE POINT OF SPLITTING THE FORM IS LOST WITHOUT THIS. Six screens
 * with no rail is six screens of "how many more of these are there?" — which
 * is a worse feeling than one long form, because a long form at least shows its
 * own end. The rail is the thing that makes six short steps read as progress
 * rather than as an ambush.
 *
 * ⚠️ COMPLETED STEPS ARE CLICKABLE, AHEAD ONES ARE NOT. Going back is free —
 * nothing has been saved, and the owner correcting a digit is the commonest
 * thing that happens here. Jumping FORWARD past a step would skip its
 * validation and, on the last step, open Meta's single-use popup with the plan
 * or a PAN card still missing.
 */
export default function Stepper({
  steps,
  current,
  furthest,
  onJump,
}: {
  /** ⚠️ **PASSED IN RATHER THAN IMPORTED, SINCE §215.** The rail is no longer a
   *  fixed seven: a trial has no plan to choose and nothing to collect, so
   *  `stepsFor` drops both of those steps. Reading the full `STEPS` here would
   *  show a rep two steps they will never be taken to, which is the exact
   *  "how many more of these are there?" question this component exists to
   *  answer correctly. */
  steps: Step[];
  current: StepId;
  /** The highest step reached so far. Everything up to here is revisitable. */
  furthest: StepId;
  onJump: (step: StepId) => void;
}) {
  const currentIndex = steps.findIndex((step) => step.id === current);
  const furthestIndex = steps.findIndex((step) => step.id === furthest);

  // ⚠️ A TICK MEANS VISITED, NOT "BEFORE WHERE I AM". Keyed on the current step
  // instead, going back to step 1 would strip the ticks off steps 2-5 — which
  // to a rep who stepped back to fix one digit reads as though the answers they
  // already gave were thrown away.

  return (
    <nav aria-label="Onboarding progress" className="mb-8">
      <ol className="flex flex-wrap items-center gap-x-1 gap-y-2">
        {steps.map((step, index) => {
          const here = index === currentIndex;
          const done = !here && index < furthestIndex;
          const reachable = index <= furthestIndex;

          return (
            <li key={step.id} className="flex items-center gap-1">
              <button
                type="button"
                disabled={!reachable || here}
                onClick={() => onJump(step.id)}
                aria-current={here ? "step" : undefined}
                className={`flex items-center gap-2 rounded-full px-3 py-1.5 text-xs font-medium transition ${
                  here
                    ? "bg-neutral-900 text-white dark:bg-white dark:text-neutral-900"
                    : reachable
                      ? "text-neutral-600 hover:bg-black/5 dark:text-neutral-400 dark:hover:bg-white/10"
                      : "text-neutral-400 dark:text-neutral-600"
                }`}
              >
                <span
                  className={`flex h-4 w-4 shrink-0 items-center justify-center rounded-full text-[10px] ${
                    here
                      ? "bg-white/20 dark:bg-black/20"
                      : done
                        ? "bg-emerald-500/20 text-emerald-700 dark:text-emerald-400"
                        : "bg-black/10 dark:bg-white/10"
                  }`}
                >
                  {done ? "✓" : index + 1}
                </span>
                {step.short}
              </button>
              {index < steps.length - 1 && (
                <span aria-hidden className="text-neutral-300 dark:text-neutral-700">
                  ·
                </span>
              )}
            </li>
          );
        })}
      </ol>
    </nav>
  );
}
