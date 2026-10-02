"use client";

import Image from "next/image";
import { useEffect, useState } from "react";

import MenuImport from "@/components/menu/MenuImport";
import MenuJSONPaste from "@/components/menu/MenuJSONPaste";
import MenuItemDialog from "@/components/MenuItemDialog";
import PortionsControl from "@/components/menu/PortionsControl";
import CatalogNotice from "@/components/CatalogNotice";
import { PageHeader } from "@/components/PageHeader";
import SectionHeader from "@/components/SectionHeader";
import {
  ApiError,
  createCategory,
  createMenuItem,
  deleteCategory,
  deleteMenuItem,
  deleteMenuItemImage,
  getMenu,
  MERCHANT_IMPORTS,
  MERCHANT_MENU_JSON,
  moveCategory,
  updateCategory,
  updateMenuItem,
  uploadMenuItemImage,
  type MenuCategory,
  type MenuItem,
  type MenuItemInput,
} from "@/lib/api";
import { formatPaise } from "@/lib/money";

/** Which dialog is open: an existing item, or a new one in a category. */
type Editing =
  | { mode: "edit"; item: MenuItem; categoryId: number }
  | { mode: "create"; categoryId: number };

function VegMark({ veg }: { veg: boolean }) {
  return (
    <span
      aria-label={veg ? "Vegetarian" : "Non-vegetarian"}
      title={veg ? "Vegetarian" : "Non-vegetarian"}
      className={`flex h-3.5 w-3.5 shrink-0 items-center justify-center rounded-sm border bg-white/90 ${
        veg ? "border-green-600" : "border-red-600"
      }`}
    >
      <span
        className={`block h-1.5 w-1.5 rounded-full ${veg ? "bg-green-600" : "bg-red-600"}`}
      />
    </span>
  );
}

function ItemCard({
  item,
  onEdit,
  onToggle,
  onDelete,
  onPortions,
  busy,
}: {
  item: MenuItem;
  onEdit: () => void;
  onToggle: () => void;
  onDelete: () => void;
  /** The row the portions routes returned, swapped into the menu tree. */
  onPortions: (updated: MenuItem) => void;
  busy: boolean;
}) {
  const macros = [
    item.protein_g && `P ${item.protein_g}g`,
    item.carbs_g && `C ${item.carbs_g}g`,
    item.fat_g && `F ${item.fat_g}g`,
  ].filter(Boolean) as string[];

  return (
    <article
      className={`group flex flex-col overflow-hidden rounded-xl border border-black/10 bg-white transition dark:border-white/10 dark:bg-neutral-900 ${
        item.available ? "" : "opacity-60"
      }`}
    >
      <div className="relative aspect-[4/3] w-full bg-black/5 dark:bg-white/5">
        {item.image_url ? (
          <Image
            src={item.image_url}
            alt={item.name}
            fill
            sizes="(max-width: 640px) 100vw, (max-width: 1024px) 50vw, 320px"
            className="object-cover"
          />
        ) : (
          <div className="flex h-full items-center justify-center text-sm text-neutral-400">
            No photo
          </div>
        )}

        <div className="absolute left-2 top-2 flex items-center gap-1.5">
          <VegMark veg={item.veg} />
          {item.popular && (
            <span className="rounded-full bg-white/90 px-2 py-0.5 text-[11px] font-medium text-neutral-900">
              popular
            </span>
          )}
        </div>

        {/* ⚠️ TWO DIFFERENT SENTENCES, BECAUSE THEY ARE TWO DIFFERENT FACTS.
            `sold_out_at` set means the portion counter switched this dish off
            and a top-up brings it back; null means somebody pulled it by hand
            and only they should put it back. One "unavailable" badge for both
            would hide which of those a cook is looking at. */}
        {!item.available && (
          <span className="absolute right-2 top-2 rounded-full bg-neutral-900/85 px-2 py-0.5 text-[11px] font-medium text-white">
            {item.sold_out_at ? "sold out" : "unavailable"}
          </span>
        )}
      </div>

      <div className="flex flex-1 flex-col p-3.5">
        <div className="flex items-baseline justify-between gap-2">
          <h3 className="text-sm font-medium leading-snug">{item.name}</h3>
          <span className="shrink-0 text-sm tabular-nums">
            {formatPaise(item.price_paise)}
          </span>
        </div>

        {item.description && (
          <p className="mt-1 line-clamp-2 text-xs text-neutral-500">
            {item.description}
          </p>
        )}

        {item.tags.length > 0 && (
          <div className="mt-2.5 flex flex-wrap gap-1">
            {item.tags.slice(0, 4).map((tag) => (
              <span
                key={tag}
                className="rounded-full bg-black/5 px-2 py-0.5 text-[11px] text-neutral-600 dark:bg-white/10 dark:text-neutral-400"
              >
                {tag}
              </span>
            ))}
          </div>
        )}

        <div className="mt-2.5 text-[11px] tabular-nums text-neutral-500">
          {item.calories != null ? (
            <span>
              {item.calories} kcal
              {macros.length > 0 && <span className="ml-2">{macros.join(" · ")}</span>}
            </span>
          ) : (
            <span className="text-neutral-400">Nutrition not set</span>
          )}
        </div>

        {item.ingredients.length > 0 && (
          <p className="mt-1.5 line-clamp-1 text-[11px] text-neutral-400">
            {item.ingredients.join(", ")}
          </p>
        )}

        <PortionsControl item={item} onChange={onPortions} />

        <div className="mt-3 flex items-center gap-2 border-t border-black/5 pt-3 dark:border-white/5">
          <label className="flex cursor-pointer items-center gap-1.5 text-xs text-neutral-500">
            <input
              type="checkbox"
              checked={item.available}
              onChange={onToggle}
              disabled={busy}
              className="h-3.5 w-3.5 accent-neutral-900 dark:accent-white"
            />
            available
          </label>
          <span className="flex-1" />
          <button
            onClick={onEdit}
            className="rounded px-2 py-1 text-xs text-neutral-600 transition hover:bg-black/5 dark:text-neutral-400 dark:hover:bg-white/10"
          >
            Edit
          </button>
          <button
            onClick={onDelete}
            disabled={busy}
            className="rounded px-2 py-1 text-xs text-red-600 transition hover:bg-red-500/10 disabled:opacity-50"
          >
            Delete
          </button>
        </div>
      </div>
    </article>
  );
}

export default function MenuPage() {
  const [categories, setCategories] = useState<MenuCategory[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busyId, setBusyId] = useState<number | null>(null);
  const [editing, setEditing] = useState<Editing | null>(null);
  const [newSection, setNewSection] = useState<string | null>(null);
  // Section mutations renumber siblings server-side, so they refetch rather
  // than patch local state — a local edit would drift out of sync.
  const [sectionBusy, setSectionBusy] = useState(false);
  const [importing, setImporting] = useState(false);

  useEffect(() => {
    let active = true;

    // Promise chain, not `void loadAsync()` — React Compiler's
    // set-state-in-effect rule rejects a synchronous-looking call in an effect
    // body even when the setState happens after an await.
    getMenu()
      .then((data) => {
        if (!active) return;
        setCategories(data);
        setError(null);
      })
      .catch((err) => {
        if (!active) return;
        setError(err instanceof ApiError ? err.message : "Could not load the menu.");
      });

    return () => {
      active = false;
    };
  }, []);

  /** Re-read the menu after an import published into it.
   *
   *  The importer creates categories as well as dishes, so patching the local
   *  tree would mean re-implementing what the server just did. A refetch of a
   *  menu the reviewer is already looking at is cheap and cannot disagree. */
  function refresh() {
    getMenu()
      .then(setCategories)
      .catch((err) =>
        setError(
          err instanceof ApiError ? err.message : "Could not load the menu.",
        ),
      );
  }

  function replaceItem(updated: MenuItem) {
    setCategories((prev) =>
      (prev ?? []).map((c) => ({
        ...c,
        items: c.items.map((i) => (i.id === updated.id ? updated : i)),
      })),
    );
    // Keep the open dialog showing the row that was just written, so an image
    // upload appears immediately instead of after a close-and-reopen.
    setEditing((e) =>
      e?.mode === "edit" && e.item.id === updated.id ? { ...e, item: updated } : e,
    );
  }

  async function withBusy(id: number, fn: () => Promise<void>) {
    setBusyId(id);
    try {
      await fn();
      setError(null);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Something went wrong.");
    } finally {
      setBusyId(null);
    }
  }

  const toggle = (item: MenuItem) =>
    withBusy(item.id, async () =>
      replaceItem(await updateMenuItem(item.id, { available: !item.available })),
    );

  const remove = (item: MenuItem) =>
    withBusy(item.id, async () => {
      await deleteMenuItem(item.id);
      setCategories((prev) =>
        (prev ?? []).map((c) => ({
          ...c,
          items: c.items.filter((i) => i.id !== item.id),
        })),
      );
    });

  async function save(body: MenuItemInput) {
    if (!editing) return;

    if (editing.mode === "edit") {
      const moved = body.category_id !== editing.item.category_id;

      await withBusy(editing.item.id, async () => {
        const updated = await updateMenuItem(editing.item.id, body);
        // replaceItem swaps the row in place, which is wrong once the item
        // belongs to a different section — refetch so it renders under its new
        // heading and both item counts are right.
        if (moved) setCategories(await getMenu());
        else replaceItem(updated);
      });

      setEditing(null);
      return;
    }

    await withBusy(-1, async () => {
      const created = await createMenuItem({
        ...body,
        category_id: editing.categoryId,
      });
      setCategories((prev) =>
        (prev ?? []).map((c) =>
          c.id === editing.categoryId ? { ...c, items: [...c.items, created] } : c,
        ),
      );
      // Straight into edit mode: the photo control needs a saved item to
      // attach to, and this is the moment the user wants to add one.
      setEditing({ mode: "edit", item: created, categoryId: editing.categoryId });
    });
  }

  const uploadImage = (file: File) => {
    if (editing?.mode !== "edit") return Promise.resolve();
    const id = editing.item.id;
    return withBusy(id, async () => replaceItem(await uploadMenuItemImage(id, file)));
  };

  const removeImage = () => {
    if (editing?.mode !== "edit") return Promise.resolve();
    const id = editing.item.id;
    return withBusy(id, async () => replaceItem(await deleteMenuItemImage(id)));
  };

  /** Run a section mutation, then refetch. */
  async function withSection(fn: () => Promise<MenuCategory[] | void>) {
    setSectionBusy(true);
    try {
      const result = await fn();
      setCategories(result ?? (await getMenu()));
      setError(null);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Something went wrong.");
    } finally {
      setSectionBusy(false);
    }
  }

  const renameSection = (id: number, title: string) =>
    withSection(async () => {
      await updateCategory(id, title);
    });

  const moveSection = (id: number, direction: "up" | "down") =>
    withSection(() => moveCategory(id, direction));

  const removeSection = (id: number) =>
    withSection(async () => {
      await deleteCategory(id);
    });

  const addSection = () =>
    withSection(async () => {
      await createCategory((newSection ?? "").trim());
      setNewSection(null);
    });

  const editingCategory = categories?.find((c) => c.id === editing?.categoryId);
  const sectionOptions = (categories ?? []).map((c) => ({
    id: c.id,
    title: c.title,
  }));

  return (
    <>
      <PageHeader
        title="Menu"
        subtitle="What the WhatsApp agent can offer. Turning an item off hides it from diners immediately."
      />

      {/* Renders nothing unless a catalog is connected AND something is
          missing from it. Placed here rather than on the WhatsApp page because
          the fix — uploading a photo — happens on this screen. */}
      <CatalogNotice />

      {/* Collapsed by default. A menu already in the console does not need
          importing, and a permanently-open upload box on the page a restaurant
          uses every day is an invitation to import a second copy of a menu
          that is already there. */}
      <div className="mb-8">
        {importing ? (
          <MenuImport
            base={MERCHANT_IMPORTS}
            onPublished={() => {
              setImporting(false);
              refresh();
            }}
          />
        ) : (
          // Two ways in, on one line, because they are the same errand: get a
          // menu onto the board without typing forty dishes. Which one you use
          // depends on what you have in your hand, not on what you are trying
          // to do.
          <div className="flex flex-wrap items-center gap-x-4 gap-y-2">
            <button
              onClick={() => setImporting(true)}
              className="text-sm text-neutral-600 underline underline-offset-4 dark:text-neutral-400"
            >
              Import a menu from PDF
            </button>
            <MenuJSONPaste base={MERCHANT_MENU_JSON} onImported={refresh} />
          </div>
        )}
      </div>

      {error && (
        <p
          role="alert"
          className="mb-6 rounded-lg border border-red-500/30 bg-red-500/10 px-3 py-2 text-sm text-red-700 dark:text-red-300"
        >
          {error}
        </p>
      )}

      {categories === null ? (
        <p className="text-sm text-neutral-500">Loading menu…</p>
      ) : (
        <div className="space-y-10">
          {categories.map((category, index) => (
            <section key={category.id}>
              <SectionHeader
                category={category}
                isFirst={index === 0}
                isLast={index === categories.length - 1}
                busy={sectionBusy}
                onRename={(title) => renameSection(category.id, title)}
                onMove={(direction) => moveSection(category.id, direction)}
                onDelete={() => removeSection(category.id)}
                onAddItem={() =>
                  setEditing({ mode: "create", categoryId: category.id })
                }
              />

              {category.items.length === 0 ? (
                <p className="rounded-xl border border-dashed border-black/15 px-4 py-6 text-center text-sm text-neutral-500 dark:border-white/15">
                  Nothing in this section yet.
                </p>
              ) : (
                <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-3 xl:grid-cols-4">
                  {category.items.map((item) => (
                    <ItemCard
                      key={item.id}
                      item={item}
                      busy={busyId === item.id}
                      onEdit={() =>
                        setEditing({ mode: "edit", item, categoryId: category.id })
                      }
                      onToggle={() => toggle(item)}
                      onDelete={() => remove(item)}
                      // `replaceItem`, not a refetch: a portion movement
                      // changes one row, and the server already returned it.
                      // It carries `available` too, so the card's badge
                      // follows the counter off and back on.
                      onPortions={replaceItem}
                    />
                  ))}
                </div>
              )}
            </section>
          ))}

          {/* ------------------------------------------------ new section */}
          {newSection === null ? (
            <button
              onClick={() => setNewSection("")}
              className="w-full rounded-xl border border-dashed border-black/20 px-4 py-4 text-sm text-neutral-500 transition hover:border-neutral-500 hover:text-neutral-900 dark:border-white/20 dark:hover:text-white"
            >
              + New section
            </button>
          ) : (
            <div className="flex flex-wrap gap-2 rounded-xl border border-black/15 p-3 dark:border-white/15">
              <input
                value={newSection}
                onChange={(e) => setNewSection(e.target.value)}
                onKeyDown={(e) => {
                  if (e.key === "Enter" && newSection.trim()) void addSection();
                  if (e.key === "Escape") setNewSection(null);
                }}
                placeholder="Beverages"
                autoFocus
                maxLength={80}
                aria-label="New section name"
                className="min-w-48 flex-1 rounded-lg border border-black/15 bg-transparent px-3 py-1.5 text-sm outline-none focus:border-neutral-500 dark:border-white/15"
              />
              <button
                onClick={() => void addSection()}
                disabled={!newSection.trim() || sectionBusy}
                className="rounded-lg bg-neutral-900 px-3 py-1.5 text-sm font-medium text-white disabled:opacity-50 dark:bg-white dark:text-neutral-900"
              >
                Add section
              </button>
              <button
                onClick={() => setNewSection(null)}
                className="rounded-lg border border-black/15 px-3 py-1.5 text-sm dark:border-white/15"
              >
                Cancel
              </button>
            </div>
          )}
        </div>
      )}

      {editing && (
        <MenuItemDialog
          item={editing.mode === "edit" ? editing.item : null}
          categoryId={editingCategory?.id ?? editing.categoryId}
          categories={sectionOptions}
          onSave={save}
          onUploadImage={uploadImage}
          onRemoveImage={removeImage}
          onClose={() => setEditing(null)}
          busy={busyId !== null}
        />
      )}
    </>
  );
}
