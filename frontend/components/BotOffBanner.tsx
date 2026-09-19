"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import { useEffect, useState } from "react";

import { ApiError, getWhatsAppConnection } from "@/lib/api";

/**
 * "The bot is switched off and diners are not being answered."
 *
 * ⚠️ THIS EXISTS BECAUSE THE SWITCH BEING OFF HAS NOW COST TWO CUSTOMERS AND
 * SEVEN DAYS BETWEEN THEM. §150: 54 inbound messages ignored over three days.
 * §152: 73 in twenty-four hours, four days later, same cause. Both times the
 * product behaved exactly as designed — a switched-off bot must stay quiet —
 * and both times the only way anyone found out was a person asking why a
 * customer had been ignored.
 *
 * ⚠️ IN THE CONSOLE SHELL, NOT ON THE WHATSAPP PAGE. That page already says
 * "Switched off" in two places, and it is the page nobody opens during a
 * service: the switch is set once and then lived with. The whole failure is
 * that the state is invisible from where the owner actually works, so this
 * renders above every console page — Orders most of all.
 *
 * ⚠️ AND IT IS NOT DISMISSIBLE. A notice you can close is a notice that is
 * closed during the lunch rush and never seen again, which is precisely the
 * outcome it exists to prevent. It disappears when the bot is turned back on
 * and at no other time.
 *
 * Renders nothing while loading, nothing when the bot is on, and nothing for
 * an account with no WhatsApp connection at all — a restaurant mid-onboarding
 * should not be told its bot is off.
 */
export default function BotOffBanner() {
  const [off, setOff] = useState(false);
  const pathname = usePathname();

  useEffect(() => {
    let active = true;
    getWhatsAppConnection()
      .then((connection) => {
        if (!active) return;
        // `connected` guards the onboarding case: the backend reports
        // `bot_enabled: true` when there is no account row, but a restaurant
        // that has not connected WhatsApp has no bot to have switched off.
        setOff(connection.connected && !connection.bot_enabled);
      })
      .catch((err) => {
        // 409 (no restaurant yet) and 401 (session lapsed) are both ordinary
        // here. This is a secondary notice and must never be the thing that
        // puts an error on someone's screen — same rule as `CatalogNotice`.
        if (err instanceof ApiError) return;
        throw err;
      });
    return () => {
      active = false;
    };
    // ⚠️ RE-READ ON NAVIGATION. The console is a single-page app, so without
    // this the banner would reflect whatever was true when the tab was opened
    // — including staying up for the rest of the session after the owner has
    // just turned the bot back on, which would teach them to ignore it.
  }, [pathname]);

  if (!off) return null;

  return (
    <div
      role="alert"
      className="border-b border-amber-500/30 bg-amber-500/10 px-4 py-3 text-sm text-amber-900 dark:text-amber-200"
    >
      <div className="mx-auto flex w-full max-w-6xl flex-wrap items-center gap-x-3 gap-y-1">
        <span className="font-medium">
          The ordering bot is switched off.
        </span>
        <span className="opacity-90">
          Diners messaging you on WhatsApp are not being answered by anyone.
          Orders already placed still get their updates.
        </span>
        <Link
          href="/whatsapp"
          className="font-medium underline underline-offset-2 hover:opacity-80"
        >
          Turn it back on
        </Link>
      </div>
    </div>
  );
}
