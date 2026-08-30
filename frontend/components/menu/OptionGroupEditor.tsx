"use client";

import { useCallback, useState } from "react";

import type { MenuOptionGroupInput, MenuOptionInput } from "@/lib/api";

/**
 * Editing the questions a dish asks a diner.
 *
 * THE FIRST REPEATABLE-ROW EDITOR IN THIS CONSOLE. `ChipInput` is the only
 * other add/remove list, and its element type is a bare string: it removes by
 * `values.filter(v => v !== value)` and keys by `key={value}`, so it cannot
 * survive two rows that are blank or identical — which is exactly the state a
 * half-typed option list is in for most of its life.
 *
 * So every row carries a client-side `uid` that never reaches the API. It is
 * what React keys on and what removal matches, and it is why a group with two
 * empty options does not collapse into one while somebody is typing.
 *
 * ⚠️ PRICES ARE TYPED IN RUPEES AND STORED IN PAISE. The backend deals only in
 * integer paise (README §5) and this is the boundary. `+40` here means ₹40 and
 * is sent as 4000. A negative delta is allowed on purpose — "small, −₹30" is a
 * real menu line.
 */

const MAX_GROUPS = 6;
const MAX_OPTIONS = 10;

/** A row as the editor holds it: the API shape plus a key React can rely on. */
type OptionRow = MenuOptionInput & { uid: string };

// `min_select` and `max_select` are OPTIONAL on the API input type — the server
// has defaults — and REQUIRED here. The editor always knows both, because the
// "Allow several" and "Required" checkboxes are derived from them, and leaving
// them optional would put a `?? 1` at every read site where a missing value
// would silently mean something different from what the checkbox showed.
type GroupRow = Omit<
  MenuOptionGroupInput,
  "options" | "min_select" | "max_select"
> & {
  uid: string;
  min_select: number;
  max_select: number;
  options: OptionRow[];
};

let counter = 0;
const uid = () => `r${(counter += 1)}`;

export function toRows(
  groups: MenuOptionGroupInput[] | undefined,
): GroupRow[] {
  return (groups ?? []).map((group) => ({
    ...group,
    uid: uid(),
    min_select: group.min_select ?? 0,
    max_select: group.max_select ?? 1,
    options: (group.options ?? []).map((option) => ({ ...option, uid: uid() })),
  }));
}

/** Strip the editor's own keys before the rows go to the API.
 *
 *  `uid` is a render key, not data. Pydantic would ignore it rather than
 *  refuse it, which is precisely why the projection is explicit: a field that
 *  is silently dropped is one nobody notices is being sent. */
export function toPayload(groups: GroupRow[]): MenuOptionGroupInput[] {
  return groups.map((group) => ({
    title: group.title,
    min_select: group.min_select,
    max_select: group.max_select,
    options: group.options.map((option) => ({
      name: option.name,
      price_delta_paise: option.price_delta_paise ?? 0,
      available: option.available ?? true,
      is_default: option.is_default ?? false,
    })),
  }));
}

const field =
  "w-full rounded-lg border border-black/15 bg-transparent px-2.5 py-1.5 text-sm outline-none transition focus:border-neutral-500 dark:border-white/15";
const ghost =
  "w-full rounded-lg border border-transparent bg-transparent px-2.5 py-1.5 text-sm outline-none transition hover:border-black/15 focus:border-neutral-500 dark:hover:border-white/15";
const iconButton =
  "rounded-md px-1.5 py-1 text-xs text-neutral-500 transition hover:bg-black/5 hover:text-neutral-800 dark:hover:bg-white/10 dark:hover:text-neutral-200";

export default function OptionGroupEditor({
  groups,
  onChange,
}: {
  groups: GroupRow[];
  onChange: (next: GroupRow[]) => void;
}) {
  const patchGroup = useCallback(
    (groupUid: string, patch: Partial<GroupRow>) =>
      onChange(
        groups.map((g) => (g.uid === groupUid ? { ...g, ...patch } : g)),
      ),
    [groups, onChange],
  );

  const addGroup = () =>
    onChange([
      ...groups,
      {
        uid: uid(),
        title: "",
        min_select: 0,
        max_select: 1,
        options: [{ uid: uid(), name: "", price_delta_paise: 0 }],
      },
    ]);

  return (
    <div>
      <div className="flex items-baseline justify-between gap-3">
        <h3 className="text-sm font-medium">Customizations</h3>
        <span className="text-xs text-neutral-500">
          {groups.length}/{MAX_GROUPS}
        </span>
      </div>
      <p className="mt-1 text-xs text-neutral-500">
        Questions asked when someone orders this dish — sauces, size, spice.
        Extras can add to the price.
      </p>

      <div className="mt-3 space-y-3">
        {groups.map((group) => (
          <GroupCard
            key={group.uid}
            group={group}
            onPatch={(patch) => patchGroup(group.uid, patch)}
            onRemove={() =>
              onChange(groups.filter((g) => g.uid !== group.uid))
            }
          />
        ))}
      </div>

      {groups.length < MAX_GROUPS && (
        <button
          type="button"
          onClick={addGroup}
          className="mt-3 w-full rounded-lg border border-dashed border-black/20 px-3 py-2 text-sm text-neutral-500 transition hover:border-black/40 hover:text-neutral-800 dark:border-white/20 dark:hover:border-white/40 dark:hover:text-neutral-200"
        >
          + Add a question
        </button>
      )}
    </div>
  );
}

function GroupCard({
  group,
  onPatch,
  onRemove,
}: {
  group: GroupRow;
  onPatch: (patch: Partial<GroupRow>) => void;
  onRemove: () => void;
}) {
  const multiple = group.max_select > 1;
  // `min_select >= 1` IS required — there is no separate flag, here or in the
  // database, because two fields that must agree drift apart.
  const required = group.min_select >= 1;

  const patchOption = (optionUid: string, patch: Partial<OptionRow>) =>
    onPatch({
      options: group.options.map((o) =>
        o.uid === optionUid ? { ...o, ...patch } : o,
      ),
    });

  return (
    <div className="rounded-lg border border-black/10 p-3 dark:border-white/10">
      <div className="flex items-center gap-2">
        <input
          value={group.title}
          onChange={(event) => onPatch({ title: event.target.value })}
          placeholder="Question — e.g. Sauces"
          className={`${ghost} font-medium`}
          aria-label="Question"
        />
        <button
          type="button"
          onClick={onRemove}
          className={`${iconButton} shrink-0 hover:text-red-600`}
          aria-label={`Remove ${group.title || "question"}`}
        >
          Remove
        </button>
      </div>

      <div className="mt-2 flex flex-wrap items-center gap-4 border-t border-black/5 pt-2 text-xs dark:border-white/5">
        <label className="flex items-center gap-1.5">
          <input
            type="checkbox"
            checked={multiple}
            onChange={(event) =>
              onPatch({
                max_select: event.target.checked ? MAX_OPTIONS : 1,
                // Dropping to single-select cannot leave a minimum above one,
                // which would be a group nobody could ever satisfy — the API
                // refuses it at 422 and this stops it being typed at all.
                min_select: event.target.checked
                  ? group.min_select
                  : Math.min(group.min_select, 1),
              })
            }
          />
          Allow several
        </label>
        <label className="flex items-center gap-1.5">
          <input
            type="checkbox"
            checked={required}
            onChange={(event) =>
              onPatch({ min_select: event.target.checked ? 1 : 0 })
            }
          />
          Required
        </label>
        {required && (
          <span className="text-neutral-500">
            The dish can&rsquo;t be ordered until this is answered.
          </span>
        )}
      </div>

      <div className="mt-2 space-y-1">
        {group.options.map((option) => (
          <OptionRowEditor
            key={option.uid}
            option={option}
            onPatch={(patch) => patchOption(option.uid, patch)}
            onRemove={() =>
              onPatch({
                options: group.options.filter((o) => o.uid !== option.uid),
              })
            }
            canRemove={group.options.length > 1}
          />
        ))}
      </div>

      {group.options.length < MAX_OPTIONS && (
        <button
          type="button"
          onClick={() =>
            onPatch({
              options: [
                ...group.options,
                { uid: uid(), name: "", price_delta_paise: 0 },
              ],
            })
          }
          className="mt-1.5 text-xs text-neutral-500 transition hover:text-neutral-800 dark:hover:text-neutral-200"
        >
          + Add an option
        </button>
      )}
    </div>
  );
}

function OptionRowEditor({
  option,
  onPatch,
  onRemove,
  canRemove,
}: {
  option: OptionRow;
  onPatch: (patch: Partial<OptionRow>) => void;
  onRemove: () => void;
  canRemove: boolean;
}) {
  // Held locally while typing so "-" and "4." are legal intermediate states,
  // committed on blur. The same reason `MenuImport`'s price cell does it: a
  // parse on every keystroke makes a minus sign impossible to type.
  const [rupees, setRupees] = useState(() =>
    option.price_delta_paise ? String(option.price_delta_paise / 100) : "",
  );
  // STATE, NOT A REF. A ref read during render does not re-render, so the
  // invalid border would only appear on some later unrelated update — which is
  // exactly the "looks fine, silently wrong" failure this flag exists to
  // prevent.
  const [invalid, setInvalid] = useState(false);

  const commit = () => {
    const text = rupees.trim();
    if (!text) {
      setInvalid(false);
      onPatch({ price_delta_paise: 0 });
      return;
    }
    const value = Number(text);
    const bad = !Number.isFinite(value);
    setInvalid(bad);
    if (!bad) onPatch({ price_delta_paise: Math.round(value * 100) });
  };

  return (
    <div className="flex items-center gap-2">
      <input
        value={option.name}
        onChange={(event) => onPatch({ name: event.target.value })}
        placeholder="Option — e.g. Peri peri"
        className={ghost}
        aria-label="Option name"
      />
      <div className="relative w-28 shrink-0">
        <span className="pointer-events-none absolute left-2.5 top-1/2 -translate-y-1/2 text-sm text-neutral-500">
          ₹
        </span>
        <input
          value={rupees}
          onChange={(event) => setRupees(event.target.value)}
          onBlur={commit}
          placeholder="0"
          inputMode="decimal"
          className={`${field} pl-5 tabular-nums ${
            invalid ? "border-red-500/60" : ""
          }`}
          aria-label="Extra cost"
        />
      </div>
      <label
        className="flex shrink-0 items-center gap-1.5 text-xs text-neutral-500"
        title="Uncheck when this option is off today"
      >
        <input
          type="checkbox"
          checked={option.available ?? true}
          onChange={(event) => onPatch({ available: event.target.checked })}
        />
        On
      </label>
      <button
        type="button"
        onClick={onRemove}
        disabled={!canRemove}
        className={`${iconButton} shrink-0 disabled:cursor-not-allowed disabled:opacity-30`}
        aria-label={`Remove ${option.name || "option"}`}
      >
        ✕
      </button>
    </div>
  );
}

export type { GroupRow, OptionRow };
