"use client";

import { useEffect, useRef, useState } from "react";

import ChipInput from "@/components/ChipInput";
import ImageUpload from "@/components/ImageUpload";
import OptionGroupEditor, {
  toPayload,
  toRows,
  type GroupRow,
} from "@/components/menu/OptionGroupEditor";
import type { MenuItem, MenuItemInput } from "@/lib/api";
import { paiseToRupeeInput, parseRupeesToPaise } from "@/lib/money";

const SPICE = ["none", "mild", "medium", "hot"] as const;

const TAG_SUGGESTIONS = [
  "spicy",
  "tangy",
  "sweet",
  "creamy",
  "crispy",
  "smoky",
  "grilled",
  "rich",
  "comfort",
  "high protein",
];

type Form = {
  name: string;
  rupees: string;
  description: string;
  veg: boolean;
  spice: string;
  popular: boolean;
  available: boolean;
  calories: string;
  protein: string;
  carbs: string;
  fat: string;
  ingredients: string[];
  tags: string[];
  optionGroups: GroupRow[];
};

function toForm(item: MenuItem | null): Form {
  return {
    name: item?.name ?? "",
    rupees: item ? paiseToRupeeInput(item.price_paise) : "",
    description: item?.description ?? "",
    veg: item?.veg ?? true,
    spice: item?.spice ?? "none",
    popular: item?.popular ?? false,
    available: item?.available ?? true,
    // Empty string, not "0" — an unknown macro must stay unknown.
    calories: item?.calories != null ? String(item.calories) : "",
    protein: item?.protein_g ?? "",
    carbs: item?.carbs_g ?? "",
    fat: item?.fat_g ?? "",
    ingredients: item?.ingredients ?? [],
    tags: item?.tags ?? [],
    // Seeded once, like the rest of this form. `toRows` attaches the
    // client-side keys the editor needs and the API never sees.
    optionGroups: toRows(item?.option_groups),
  };
}

/** "" → null (unknown), otherwise a validated number. `false` means invalid. */
function optionalNumber(raw: string, max: number): number | null | false {
  const trimmed = raw.trim();
  if (!trimmed) return null;
  if (!/^\d*\.?\d*$/.test(trimmed)) return false;
  const value = Number(trimmed);
  if (!Number.isFinite(value) || value < 0 || value > max) return false;
  return value;
}

export default function MenuItemDialog({
  item,
  categoryId,
  categories,
  onSave,
  onUploadImage,
  onRemoveImage,
  onClose,
  busy,
}: {
  item: MenuItem | null;
  categoryId: number;
  categories: { id: number; title: string }[];
  onSave: (body: MenuItemInput) => Promise<void>;
  onUploadImage: (file: File) => Promise<void>;
  onRemoveImage: () => Promise<void>;
  onClose: () => void;
  busy: boolean;
}) {
  const [form, setForm] = useState<Form>(() => toForm(item));
  // Which section the item belongs to. Changing this moves it.
  const [sectionId, setSectionId] = useState(item?.category_id ?? categoryId);
  const [problem, setProblem] = useState<string | null>(null);
  const panelRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    function onKey(e: KeyboardEvent) {
      if (e.key === "Escape") onClose();
    }
    document.addEventListener("keydown", onKey);
    // Stop the page behind the modal scrolling under it.
    const previous = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    return () => {
      document.removeEventListener("keydown", onKey);
      document.body.style.overflow = previous;
    };
  }, [onClose]);

  const set = <K extends keyof Form>(key: K, value: Form[K]) =>
    setForm((f) => ({ ...f, [key]: value }));

  async function submit() {
    const paise = parseRupeesToPaise(form.rupees);
    if (!form.name.trim()) return setProblem("Give the item a name.");
    if (paise === null) return setProblem("Enter a price like 240 or 240.50");

    const calories = optionalNumber(form.calories, 20_000);
    const protein = optionalNumber(form.protein, 2000);
    const carbs = optionalNumber(form.carbs, 2000);
    const fat = optionalNumber(form.fat, 2000);
    if (calories === false || protein === false || carbs === false || fat === false) {
      return setProblem("Nutrition values must be positive numbers, or left blank.");
    }

    // Checked here rather than left to the 422, because the API's message
    // names a field and this one can name the question the restaurant is
    // looking at. Blank rows are the normal state of a half-typed group, so
    // they are only a problem at save time.
    for (const group of form.optionGroups) {
      if (!group.title.trim()) {
        setProblem("Every customization needs a question — e.g. \u201cSauces\u201d.");
        return;
      }
      if (group.options.some((option) => !option.name.trim())) {
        setProblem(`Every option under \u201c${group.title.trim()}\u201d needs a name.`);
        return;
      }
      if (group.min_select > group.options.length) {
        setProblem(
          `\u201c${group.title.trim()}\u201d is required but has nothing to choose.`,
        );
        return;
      }
    }

    setProblem(null);
    await onSave({
      category_id: sectionId,
      name: form.name.trim(),
      price_paise: paise,
      description: form.description.trim() || null,
      veg: form.veg,
      spice: form.spice,
      popular: form.popular,
      available: form.available,
      calories: calories as number | null,
      // Sent as strings so the exact decimal reaches Postgres NUMERIC intact.
      protein_g: protein === null ? null : String(protein),
      carbs_g: carbs === null ? null : String(carbs),
      fat_g: fat === null ? null : String(fat),
      ingredients: form.ingredients,
      tags: form.tags,
      option_groups: toPayload(form.optionGroups),
    });
  }

  const field =
    "mt-1.5 w-full rounded-lg border border-black/15 bg-transparent px-3 py-2 text-sm outline-none transition focus:border-neutral-500 dark:border-white/15";

  return (
    <div
      className="fixed inset-0 z-50 flex items-start justify-center overflow-y-auto bg-black/50 p-4 py-10"
      onMouseDown={(e) => {
        // Only a click that starts on the backdrop closes — a drag that ends
        // there after selecting text inside the form should not.
        if (!panelRef.current?.contains(e.target as Node)) onClose();
      }}
    >
      <div
        ref={panelRef}
        role="dialog"
        aria-modal="true"
        aria-label={item ? `Edit ${item.name}` : "New menu item"}
        className="w-full max-w-3xl rounded-xl border border-black/10 bg-white p-6 shadow-xl dark:border-white/10 dark:bg-neutral-900"
      >
        <div className="mb-6 flex items-start justify-between gap-4">
          <div>
            <h2 className="text-lg font-semibold tracking-tight">
              {item ? item.name : "New item"}
            </h2>
            <p className="mt-0.5 text-sm text-neutral-500">
              {categories.find((c) => c.id === sectionId)?.title ?? ""}
            </p>
          </div>
          <button
            onClick={onClose}
            aria-label="Close"
            className="rounded-lg px-2 py-1 text-neutral-500 transition hover:bg-black/5 dark:hover:bg-white/10"
          >
            ✕
          </button>
        </div>

        {problem && (
          <p
            role="alert"
            className="mb-5 rounded-lg border border-red-500/30 bg-red-500/10 px-3 py-2 text-sm text-red-700 dark:text-red-300"
          >
            {problem}
          </p>
        )}

        <div className="grid gap-6 sm:grid-cols-[280px_1fr]">
          {/* ---------------------------------------------------- photo */}
          <div>
            <span className="block text-sm font-medium">Photo</span>
            <div className="mt-1.5">
              <ImageUpload
                imageUrl={item?.image_url ?? null}
                onSelect={(file) => void onUploadImage(file)}
                onRemove={() => void onRemoveImage()}
                busy={busy}
                disabled={!item}
                disabledHint="Save the item first, then add a photo."
              />
            </div>
          </div>

          {/* ---------------------------------------------------- details */}
          <div className="space-y-4">
            <div className="grid gap-4 sm:grid-cols-[1fr_140px]">
              <div>
                <label htmlFor="mi-name" className="block text-sm font-medium">
                  Name
                </label>
                <input
                  id="mi-name"
                  value={form.name}
                  onChange={(e) => set("name", e.target.value)}
                  autoFocus
                  className={field}
                />
              </div>
              <div>
                <label htmlFor="mi-price" className="block text-sm font-medium">
                  Price (₹)
                </label>
                <input
                  id="mi-price"
                  value={form.rupees}
                  onChange={(e) => set("rupees", e.target.value)}
                  inputMode="decimal"
                  placeholder="240"
                  className={`${field} tabular-nums`}
                />
              </div>
            </div>

            <div>
              <label htmlFor="mi-desc" className="block text-sm font-medium">
                Description
              </label>
              <textarea
                id="mi-desc"
                value={form.description}
                onChange={(e) => set("description", e.target.value)}
                rows={2}
                maxLength={500}
                placeholder="Char-grilled cottage cheese, mint chutney"
                className={`${field} resize-y`}
              />
            </div>

            <div className="flex flex-wrap items-end gap-4">
              <div>
                <label htmlFor="mi-section" className="block text-sm font-medium">
                  Section
                </label>
                <select
                  id="mi-section"
                  value={sectionId}
                  onChange={(e) => setSectionId(Number(e.target.value))}
                  className={`${field} w-44`}
                >
                  {categories.map((c) => (
                    <option key={c.id} value={c.id}>
                      {c.title}
                    </option>
                  ))}
                </select>
              </div>

              <div>
                <label htmlFor="mi-spice" className="block text-sm font-medium">
                  Spice level
                </label>
                <select
                  id="mi-spice"
                  value={form.spice}
                  onChange={(e) => set("spice", e.target.value)}
                  className={`${field} w-32`}
                >
                  {SPICE.map((s) => (
                    <option key={s} value={s}>
                      {s}
                    </option>
                  ))}
                </select>
              </div>

              {(
                [
                  ["veg", "Vegetarian"],
                  ["popular", "Popular"],
                  ["available", "Available"],
                ] as const
              ).map(([key, label]) => (
                <label key={key} className="flex items-center gap-2 pb-2.5 text-sm">
                  <input
                    type="checkbox"
                    checked={form[key]}
                    onChange={(e) => set(key, e.target.checked)}
                    className="h-4 w-4 accent-neutral-900 dark:accent-white"
                  />
                  {label}
                </label>
              ))}
            </div>
          </div>
        </div>

        {/* ------------------------------------------------------ macros */}
        <fieldset className="mt-6 border-t border-black/10 pt-5 dark:border-white/10">
          <legend className="sr-only">Nutrition</legend>
          <div className="mb-3 flex items-baseline gap-2">
            <span className="text-sm font-medium">Nutrition</span>
            <span className="text-xs text-neutral-500">
              per serving — leave blank if unknown, don&apos;t guess
            </span>
          </div>
          <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
            {(
              [
                ["calories", "Calories (kcal)"],
                ["protein", "Protein (g)"],
                ["carbs", "Carbs (g)"],
                ["fat", "Fat (g)"],
              ] as const
            ).map(([key, label]) => (
              <div key={key}>
                <label htmlFor={`mi-${key}`} className="block text-xs text-neutral-500">
                  {label}
                </label>
                <input
                  id={`mi-${key}`}
                  value={form[key]}
                  onChange={(e) => set(key, e.target.value)}
                  inputMode="decimal"
                  placeholder="—"
                  className={`${field} tabular-nums`}
                />
              </div>
            ))}
          </div>
        </fieldset>

        {/* ------------------------------------------ ingredients + tags */}
        <div className="mt-6 grid gap-5 border-t border-black/10 pt-5 sm:grid-cols-2 dark:border-white/10">
          <ChipInput
            label="Ingredients"
            values={form.ingredients}
            onChange={(v) => set("ingredients", v)}
            placeholder="paneer, then Enter"
            max={50}
          />
          <ChipInput
            label="Tags"
            values={form.tags}
            onChange={(v) => set("tags", v)}
            placeholder="spicy, then Enter"
            suggestions={TAG_SUGGESTIONS}
            max={12}
          />
        </div>

        {/* ------------------------------------------ customization groups */}
        <div className="mt-6 border-t border-black/10 pt-5 dark:border-white/10">
          <OptionGroupEditor
            groups={form.optionGroups}
            onChange={(next) => set("optionGroups", next)}
          />
        </div>

        <div className="mt-8 flex justify-end gap-3 border-t border-black/10 pt-5 dark:border-white/10">
          <button
            onClick={onClose}
            className="rounded-lg border border-black/15 px-4 py-2 text-sm transition hover:bg-black/5 dark:border-white/15 dark:hover:bg-white/5"
          >
            Cancel
          </button>
          <button
            onClick={submit}
            disabled={busy}
            className="rounded-lg bg-neutral-900 px-4 py-2 text-sm font-medium text-white transition hover:bg-neutral-700 disabled:opacity-50 dark:bg-white dark:text-neutral-900 dark:hover:bg-neutral-200"
          >
            {busy ? "Saving…" : item ? "Save changes" : "Create item"}
          </button>
        </div>
      </div>
    </div>
  );
}
