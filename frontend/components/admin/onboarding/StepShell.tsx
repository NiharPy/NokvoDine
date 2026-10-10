"use client";

import type { ReactNode } from "react";

import type { Step, StepId } from "./draft";

/**
 * The chrome around one step: a heading, the fields, and the two buttons.
 *
 * ⚠️ ONE PLACE FOR "BACK" AND "CONTINUE", so every step behaves identically.
 * A wizard where one screen's primary button is bottom-right and another's is
 * bottom-left is a wizard people misclick, and a misclick on the last step
 * spends a single-use Meta code.
 */
export default function StepShell({
  steps,
  step,
  subtitle,
  problem,
  children,
  onBack,
  onNext,
  nextLabel,
  nextDisabled,
  footer,
}: {
  /** ⚠️ **THE LIVE GRAPH, NOT THE FULL `STEPS` (§215).** This renders "Step 5
   *  of 7" and the step's own heading, both of which are wrong on a trial if
   *  they count steps the trial does not have — and the pay step's heading is
   *  "Create the restaurant" there, not "Payment". */
  steps: Step[];
  step: StepId;
  subtitle: string;
  problem: string | null;
  children: ReactNode;
  /** Absent on the first step — there is nowhere to go back to. */
  onBack?: () => void;
  /** Absent on the last step, where the Meta popup is the action. */
  onNext?: () => void;
  nextLabel?: string;
  nextDisabled?: boolean;
  /** Anything that belongs below the buttons — the last step's warnings. */
  footer?: ReactNode;
}) {
  const index = steps.findIndex((entry) => entry.id === step);
  const definition = steps[index];

  return (
    <div className="max-w-2xl">
      <p className="text-xs font-medium uppercase tracking-wide text-neutral-500">
        Step {index + 1} of {steps.length}
      </p>
      <h2 className="mt-1 text-xl font-semibold">{definition.title}</h2>
      <p className="mt-1.5 text-sm text-neutral-600 dark:text-neutral-400">
        {subtitle}
      </p>

      {problem && (
        <p
          role="alert"
          className="mt-5 rounded-lg border border-red-500/30 bg-red-500/10 px-3 py-2 text-sm text-red-700 dark:text-red-300"
        >
          {problem}
        </p>
      )}

      <div className="mt-6">{children}</div>

      <div className="mt-8 flex items-center justify-between gap-3 border-t border-black/10 pt-5 dark:border-white/10">
        {onBack ? (
          <button
            type="button"
            onClick={onBack}
            className="rounded-lg border border-black/15 px-4 py-2 text-sm transition hover:bg-black/5 dark:border-white/15 dark:hover:bg-white/5"
          >
            Back
          </button>
        ) : (
          <span />
        )}
        {onNext && (
          <button
            type="button"
            onClick={onNext}
            disabled={nextDisabled}
            className="rounded-lg bg-neutral-900 px-4 py-2 text-sm font-medium text-white transition hover:bg-neutral-700 disabled:opacity-50 dark:bg-white dark:text-neutral-900 dark:hover:bg-neutral-200"
          >
            {nextLabel ?? "Continue"}
          </button>
        )}
      </div>

      {footer}
    </div>
  );
}
