import type { ReactNode } from "react";

export function PageHeader({
  title,
  subtitle,
  action,
}: {
  title: string;
  subtitle?: string;
  action?: ReactNode;
}) {
  return (
    <div className="mb-6 flex flex-wrap items-start justify-between gap-4 sm:mb-8">
      <div>
        <h1 className="text-xl font-semibold tracking-tight sm:text-2xl">{title}</h1>
        {subtitle && <p className="mt-1 text-sm text-neutral-500">{subtitle}</p>}
      </div>
      {action}
    </div>
  );
}

/**
 * The state a page is in before its data model exists.
 *
 * Deliberately says what is missing rather than showing a plausible-looking
 * mock — a fake chart reads as a working feature and quietly sets the wrong
 * expectation about what has been built.
 */
export function EmptyState({
  title,
  children,
  needs,
}: {
  title: string;
  children: ReactNode;
  needs?: string[];
}) {
  return (
    <div className="rounded-xl border border-dashed border-black/15 px-4 py-8 text-center sm:px-6 sm:py-12 dark:border-white/15">
      <h2 className="text-base font-medium">{title}</h2>
      <div className="mx-auto mt-2 max-w-md text-sm text-neutral-500">{children}</div>
      {needs && needs.length > 0 && (
        <ul className="mx-auto mt-6 max-w-md space-y-1.5 text-left text-sm text-neutral-500">
          {needs.map((n) => (
            <li key={n} className="flex gap-2">
              <span aria-hidden className="text-neutral-400">
                —
              </span>
              <span>{n}</span>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
