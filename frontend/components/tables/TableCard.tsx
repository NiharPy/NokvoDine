"use client";

import { useState } from "react";

import {
  ApiError,
  closeTable,
  deleteTable,
  redoTable,
  settleTable,
  updateTable,
  type Bill,
  type Resent,
  type Table,
} from "@/lib/api";
import { formatPaise } from "@/lib/money";

/**
 * One table: its name, the code printed on it, and the QR a diner scans.
 *
 * ⚠️ **THE CODE IS SHOWN, NOT HIDDEN BEHIND THE IMAGE.** It is printed on
 * furniture and is not a secret — and an owner whose sticker is scuffed needs
 * to be able to read it off this screen and tell a diner to type it.
 *
 * Same conventions as the rest of this console: plain `useState`, no optimistic
 * updates, the server's answer is what renders.
 */
export default function TableCard({
  table,
  qr,
  onChange,
  onRemove,
}: {
  table: Table;
  qr: string | null;
  onChange: (updated: Table) => void;
  onRemove: (id: number) => void;
}) {
  const [renaming, setRenaming] = useState(false);
  const [label, setLabel] = useState(table.label);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [confirming, setConfirming] = useState(false);
  //: What the last Settle answered with. Kept on the card rather than toasted:
  //: staff read the amount back to the table, so it has to stay on screen.
  const [billed, setBilled] = useState<Bill | null>(null);
  //: What the last Redo reported. On the card rather than toasted, because
  //: "sent: 0" is the answer staff most need to still be able to read.
  const [resent, setResent] = useState<Resent | null>(null);

  async function run(work: () => Promise<void>) {
    setBusy(true);
    setError(null);
    try {
      await work();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "That didn't work.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="rounded-xl border border-black/10 bg-white p-4 dark:border-white/10 dark:bg-neutral-900">
      <div className="flex items-start justify-between gap-3">
        <div className="min-w-0">
          {renaming ? (
            <form
              onSubmit={(event) => {
                event.preventDefault();
                void run(async () => {
                  onChange(await updateTable(table.id, { label }));
                  setRenaming(false);
                });
              }}
              className="flex items-center gap-2"
            >
              <input
                autoFocus
                value={label}
                onChange={(event) => setLabel(event.target.value)}
                maxLength={40}
                className="w-32 rounded-lg border border-black/15 bg-transparent px-2 py-1 text-sm dark:border-white/20"
              />
              <button
                type="submit"
                disabled={busy}
                className="text-xs font-medium underline underline-offset-4 disabled:opacity-60"
              >
                Save
              </button>
              <button
                type="button"
                onClick={() => {
                  setLabel(table.label);
                  setRenaming(false);
                  setError(null);
                }}
                className="text-xs text-neutral-500 underline underline-offset-4"
              >
                Cancel
              </button>
            </form>
          ) : (
            <>
              <h3 className="truncate text-base font-semibold">{table.label}</h3>
              <p className="mt-0.5 font-mono text-xs text-neutral-500">
                {table.code}
              </p>
            </>
          )}
        </div>

        {/* ⚠️ OCCUPANCY LEADS, BECAUSE IT IS THE ONLY THING ON THIS PAGE THAT
            CHANGES BY ITSELF. Everything else here changes when the owner
            touches it; this changes when diners sit down, and it is what a
            floor manager opens the page to see. */}
        {table.open_sitting_id !== null ? (
          <span className="shrink-0 rounded-full border border-violet-500/40 bg-violet-500/10 px-2 py-0.5 text-[11px] font-medium text-violet-700 dark:text-violet-400">
            {table.seated} seated
          </span>
        ) : !table.active ? (
          <span className="shrink-0 rounded-full bg-black/5 px-2 py-0.5 text-[11px] font-medium text-neutral-500 dark:bg-white/10">
            Out of service
          </span>
        ) : null}
      </div>

      <div className="mt-3 flex aspect-square w-full items-center justify-center rounded-lg border border-black/[0.06] bg-white p-3 dark:border-white/[0.08]">
        {qr ? (
          // eslint-disable-next-line @next/next/no-img-element -- a blob URL
          // from an authenticated fetch; `next/image` would re-request it
          // server-side without the session cookie.
          <img
            src={qr}
            alt={`QR code for ${table.label}`}
            className="h-full w-full object-contain"
          />
        ) : table.wa_link === null ? (
          /* ⚠️ THE GAP IS EXPLAINED WHERE THE CODE WOULD HAVE BEEN. A QR built
             with no WhatsApp number opens a chat with nobody, and this sticker
             gets laminated — better an empty square that says why than a code
             that silently goes nowhere. */
          <p className="px-2 text-center text-xs leading-relaxed text-neutral-500">
            Connect your WhatsApp number in{" "}
            <a href="/whatsapp" className="underline underline-offset-2">
              WhatsApp
            </a>{" "}
            to print this code.
          </p>
        ) : (
          <p className="text-xs text-neutral-400">Loading…</p>
        )}
      </div>

      {table.open_sitting_id !== null && (
        <div className="mt-3 rounded-lg border border-violet-500/25 bg-violet-500/5 p-3">
          <p className="text-xs leading-relaxed text-neutral-600 dark:text-neutral-300">
            A group is ordering at this table. Settle the bill when they ask for
            it, then close the table when they leave — the next group starts a
            fresh bill.
          </p>

          {/* ⚠️ **THE MONEY FIRST, BECAUSE IT IS WHY SOMEBODY OPENED THIS
              CARD.** The buttons below are what staff DO; this is what they
              need to know before choosing one. Three states, said in words
              rather than left to be read off a number — a card showing
              "₹1,280" alone cannot tell anybody whether to chase it. */}
          {table.money !== null && (
            <p
              className={`mt-2 rounded-md px-2 py-1.5 text-xs font-medium ${
                table.money.paid
                  ? "bg-emerald-500/10 text-emerald-800 dark:text-emerald-300"
                  : table.money.billed_paise !== null
                    ? "bg-amber-500/10 text-amber-900 dark:text-amber-200"
                    : "bg-black/[0.04] text-neutral-700 dark:bg-white/5 dark:text-neutral-200"
              }`}
            >
              {table.money.paid ? (
                <>
                  ✅ Bill payment done —{" "}
                  {formatPaise(table.money.billed_paise ?? 0)}
                </>
              ) : table.money.billed_paise !== null ? (
                <>
                  Bill sent · {formatPaise(table.money.billed_paise)} —
                  waiting for payment
                </>
              ) : table.money.owed_paise > 0 ? (
                <>
                  {formatPaise(table.money.owed_paise)} on this table — not
                  billed yet
                </>
              ) : (
                <>Nothing ordered yet</>
              )}
            </p>
          )}
          {/* ⚠️ THE CONSEQUENCE IS NAMED BEFORE THE TAP, NOT AFTER. A member of
              staff who learns what a button did from a diner complaint has been
              ambushed by their own console. §185 made the same argument about
              the fee switch.

              ⚠️ **AND SINCE §205 THE TWO BUTTONS SAY DIFFERENT THINGS.**
              Settle sends the bill to every phone at the table; Close is
              refused by the server until that bill is paid, so the old warning
              about cancelling unpaid rounds no longer describes what happens —
              and a warning that is no longer true is worse than no warning. */}
          <p className="mt-1.5 text-[11px] leading-relaxed text-neutral-500">
            <strong>Redo</strong> sends the menu again to everyone at the
            table — useful if they closed it or want another round. It does not
            change what they have already ordered.
          </p>
          <p className="mt-1.5 text-[11px] leading-relaxed text-neutral-500">
            <strong>Settle</strong> sends an itemised bill and a payment link to
            everyone at the table. Whoever pays first settles the whole thing.
          </p>
          {billed !== null && (
            <p
              role="status"
              className="mt-2 rounded-md bg-violet-500/10 px-2 py-1.5 text-[11px] text-violet-900 dark:text-violet-200"
            >
              Bill sent to {billed.told}{" "}
              {billed.told === 1 ? "phone" : "phones"} —{" "}
              {formatPaise(billed.total_paise)} across {billed.rounds.length}{" "}
              {billed.rounds.length === 1 ? "round" : "rounds"}. They pay on
              their own phone; it is not payable from here.
            </p>
          )}
          {resent !== null && (
            <p
              role="status"
              className="mt-2 rounded-md bg-violet-500/10 px-2 py-1.5 text-[11px] text-violet-900 dark:text-violet-200"
            >
              {resent.sent > 0
                ? `Menu sent again to ${resent.sent} ${resent.sent === 1 ? "phone" : "phones"}.`
                : "Nothing was sent."}
              {resent.outside_window > 0 &&
                ` ${resent.outside_window} ${
                  resent.outside_window === 1 ? "phone has" : "phones have"
                } not messaged you in 24 hours, so WhatsApp will not let us write to them — ask them to send any message first.`}
              {resent.paused > 0 &&
                ` ${resent.paused} skipped because you are replying by hand.`}
              {resent.failed > 0 && ` ${resent.failed} did not go through.`}
            </p>
          )}
          <div className="mt-2.5 flex flex-wrap gap-2">
            {/* ⚠️ FIRST, BECAUSE IT IS THE ONE THAT CHANGES NOTHING. Settle
                bills the table and Close ends the visit; this re-sends a
                message and leaves the cart exactly as it is. The harmless
                button should not be the one somebody has to reach past. */}
            <button
              disabled={busy}
              onClick={() =>
                void run(async () => {
                  setResent(await redoTable(table.id));
                })
              }
              className="rounded-lg border border-black/15 px-3 py-1.5 text-xs font-medium disabled:opacity-60 dark:border-white/15"
            >
              Redo
            </button>
            <button
              disabled={busy}
              onClick={() =>
                void run(async () => {
                  setBilled(await settleTable(table.id));
                })
              }
              className="rounded-lg bg-neutral-900 px-3 py-1.5 text-xs font-medium text-white disabled:opacity-60 dark:bg-white dark:text-neutral-900"
            >
              Settle bill
            </button>
            <button
              disabled={busy}
              onClick={() =>
                void run(async () => {
                  onChange(await closeTable(table.id));
                })
              }
              className="rounded-lg border border-black/15 px-3 py-1.5 text-xs font-medium disabled:opacity-60 dark:border-white/15"
            >
              Close table
            </button>
          </div>
        </div>
      )}

      <div className="mt-3 flex flex-wrap items-center gap-x-3 gap-y-1.5 text-xs">
        {!renaming && (
          <button
            onClick={() => setRenaming(true)}
            className="font-medium underline underline-offset-4"
          >
            Rename
          </button>
        )}
        <button
          disabled={busy}
          onClick={() =>
            void run(async () => {
              onChange(await updateTable(table.id, { active: !table.active }));
            })
          }
          className="text-neutral-500 underline underline-offset-4 disabled:opacity-60"
        >
          {table.active ? "Take out of service" : "Put back in service"}
        </button>

        {confirming ? (
          <span className="flex items-center gap-2">
            <button
              disabled={busy}
              onClick={() =>
                void run(async () => {
                  await deleteTable(table.id);
                  onRemove(table.id);
                })
              }
              className="font-medium text-red-600 underline underline-offset-4 disabled:opacity-60"
            >
              Delete for good
            </button>
            <button
              onClick={() => setConfirming(false)}
              className="text-neutral-500 underline underline-offset-4"
            >
              Keep
            </button>
          </span>
        ) : (
          <button
            onClick={() => setConfirming(true)}
            className="text-neutral-500 underline underline-offset-4"
          >
            Delete
          </button>
        )}
      </div>

      {/* ⚠️ SAID WHERE THE DELETE IS, NOT IN A TOOLTIP. The sticker outlives
          the row: deleting a table leaves a QR on the furniture that resolves
          to nothing, and a diner scanning it gets an ordinary greeting with no
          explanation. "Out of service" keeps the code working as a refusal. */}
      {confirming && (
        <p className="mt-2 text-[11px] leading-relaxed text-neutral-500">
          The sticker already on this table will stop working. If it is only out
          of use for now, take it out of service instead.
        </p>
      )}

      {error && (
        <p role="alert" className="mt-2 text-xs text-red-600 dark:text-red-300">
          {error}
        </p>
      )}
    </div>
  );
}
