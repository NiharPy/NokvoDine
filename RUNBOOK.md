# Onboarding a restaurant — the engineer's copy

⚠️ **THIS FILE REPLACED THE APP REVIEW DEMO SCRIPT.** What used to be here
described `webhook.py`, `menu.json`, ngrok and "Spice Route Kitchen" — the
stdlib demo README §65 retired. It was still the only file called RUNBOOK
months after the thing it documented stopped being how any of this works, which
made it worse than no runbook: a stale procedure is followed.

There are two copies of this procedure, deliberately, for two audiences:

| | |
|---|---|
| **Rep-facing checklist** | https://claude.ai/code/artifact/3ceae979-668e-4650-80e5-ae36c8d569d8 |
| **This file** | the same procedure with file paths, commands and the reasoning |

The checklist is what somebody works through with an owner sitting beside them;
it carries no jargon and remembers where they got to. This file is what you
read when something in it did not happen.

⚠️ **WHEN THIS FILE AND THE CODE DISAGREE, THE CODE IS RIGHT.** Every claim
below is derived from a named module. Check the module.

---

## 0. Before any restaurant — once per deployment

| Check | Where | Why it bites |
|---|---|---|
| Console domain in **Allowed Domains** + **Valid OAuth Redirect URIs**, HTTPS | Meta App Dashboard | `frontend/components/admin/EmbeddedSignup.tsx` — the popup returns a code only to a listed domain. `localhost` cannot be made to work. |
| `WHATSAPP_APP_ID` is the **production** app | `/opt/nokvo/.env.prod` | `app/onboarding/meta.py:_subscribed_app_ids` compares against it. Wrong app id ⇒ the read-back passes while inbound goes to Meta's own 1P app. Cost hours on 2026-08-16. |
| Advanced access on both WhatsApp permissions | App Review | Approved 2026-08-26. |
| `ALERT_EMAIL_TO` set **and one watchdog email received** | `/opt/nokvo/.env.prod` | `scripts/render-alertmanager.py` writes a blackhole receiver when it is unset. Until a watchdog mail lands the alert chain is unproven — README §151. |
| `Diagnose → settings` passes | GitHub Actions | `app/core/deployment.py:check_settings` — refuses to boot on a sandbox gateway in production, and on a `development` process against a `production` database. |

---

## 1. Collect before the visit

Everything the wizard asks, in `frontend/components/admin/onboarding/draft.ts`.
The wizard blocks on **the name and nothing else** — `validateStep` refuses only
values that were entered and are wrong. That convenience is how a restaurant
goes live missing the field nobody checked, so work from a filled sheet.

- **Identity** — trading name, legal name, GSTIN, business PAN, registered
  address (the GST one, frequently a different building from the kitchen),
  cuisine, tags.
- **Operations** — location **picked on the map**, delivery radius, area name,
  hours, timezone, prep time. ⚠️ The picker is what supplies `city`, `state`
  and `pincode` as separate values; courier booking refuses an order without
  all three (README §54).
- **Money** — delivery rate **per kilometre** (README §146, cap ₹10/km),
  acceptance SLA, max concurrent orders, and bank account number + IFSC +
  holder name, **all three or none** (README §132).
- **The number** — and whether it is already live on the WhatsApp Business app,
  which decides whether §3 takes the coexistence path.

⚠️ **BANK DETAILS ARE WRITE-ONLY AND ARE NOT IN THE SAVED DRAFT.** Reloading the
wizard loses them. Once registered with Cashfree they cannot be changed by a
generic restaurant PATCH — replacing them is a support action, so the local
record can never silently name a different destination from the gateway.

---

## 2. The wizard

`STEPS` in `draft.ts`, and the order is load-bearing:

```
business → place → money → plan → documents → pay → connect
```

⚠️ **PAY SITS BEFORE CONNECT, WHICH IS §124's DECISION.** Meta's signup code is
single-use and must not be spent on a restaurant that cannot then be opened.
Entering the pay step is also where the restaurant **stops being a draft** and is
created server-side, because a payment needs something to be paid for.

The trial (README §141, §242, §243) runs to a **fixed shared deadline — 1
January 2027 (`trial.TRIAL_ENDS_AT`, midnight UTC)** — rather than for a set
number of days, so what a restaurant gets depends on when it onboards and
`start_trial` refuses everybody once the date passes. Once ever, and it unlocks
the **1-month** plan's features (narrowed in §214). `golive.entitled()` is `paid() OR trialling()`. ⚠️ **Do not widen
`paid()` to include a trial** — `why_not`, the reports and anything added later
would start answering yes for a restaurant that has paid nothing.

---

## 3. Connect WhatsApp

`app/onboarding/meta.py`, then `app/onboarding/service.py:activate`.

1. **Embedded Signup** — `FB.login` must be called synchronously inside the
   click handler. Any `await` first and the browser blocks the popup, in front
   of a customer. A blocked popup is not recoverable by clicking again: reload
   and click once.
2. **`exchange_code()`** — the short-lived code becomes a business token.
3. **`ensure_subscription()` — BEFORE registering.** A registered number can
   receive immediately and Meta does not replay messages delivered while nobody
   was subscribed.
4. **`poll_status()`** for `platform_type`, then `register_phone()` **only if
   the number is not already on the Business app.** Registering a coexistence
   number would take it away from the person running their business on it.
5. **Promotion.** `live` requires a WABA and a phone number **and**
   `subscription_verified_at`. Identity alone is not enough.
6. Provisioning, in this order — the key first, because the tracker is
   registered against an endpoint that cannot answer without a public key:
   `_provision_flow_key` → order → customize → tracking → order v2 → order v3 →
   marketing templates.

⚠️ **THE WABA AND PHONE NUMBER FROM THE POPUP ARE HINTS.** They arrive in a
browser on a NOKVO laptop. The server derives both from the token; the hints
only ever narrow a choice.

**If it did not go live:** read `last_error`, then use **Retry** — the token is
stored, so no second popup is needed. A number carrying an unknown two-step PIN
cannot be registered by us; that is recorded, not fatal, and `poll_status` may
show it already registered. A connection in `reconnecting` is a phone change or
app reinstall: Meta re-onboards automatically, usually in minutes. **Wait.**

---

## 4. Verify before leaving

Everything here is read-only and takes minutes. Skipping it is how a restaurant
finds a broken connection from a customer.

```
Diagnose → bot            status live · bot_enabled True · can_send True
                          accepts_orders True · 0 conversations paused
                          "Every gate is open."
Diagnose → flows-status   access_token present; every flow PUBLISHED
```

⚠️ **PUBLISHING A FLOW IS IRREVERSIBLE** — Meta cannot delete or update a
published flow, and it accepts layouts that render as an empty screen. Read
`flows-status` **before** `publish`, never after. A missing id is not an
emergency: `OnboardingService.repair_flows` is idempotent, the reconciler runs
it hourly, and `Repair → flows` brings that forward.

**Then send a real message from a phone that is not the owner's.** Every other
check reads our own database; this is the only one that proves a message crossed
Meta's network both ways. Reach checkout and confirm the **flow** opens rather
than the button fallback. ⚠️ Testing from the owner's handset while they type in
their Business app arms the 10-minute conversation pause and makes a working
system look broken.

**Meta-side, same visit:** display name **approved** (⚠️ `131037` refuses every
send, silently — months of sign-in codes were lost to it), quality rating and
messaging limit known, marketing templates submitted (hours to days at a human
reviewer; §128).

---

## 5. Menu and go-live

⚠️ **ASK THE TAX QUESTION OUT LOUD: "does the price on your menu already
include GST?"** `restaurants.prices_include_gst` (README §144) does not change
*whether* there is tax, only whether it is added or extracted — and
`app/invoicing/service.py` builds a real tax invoice under the **restaurant's
own GSTIN**, split into CGST and SGST. Set wrong, the product issues documents
in their name that misstate tax collected, on every order, until somebody
notices.

A dish with **no photo cannot be a catalog product at all** —
`app/catalog/product.py:80`, an image is required on Meta's side. Chat ordering
still works; browsing will not show it. `CatalogNotice` on the menu page names
every excluded dish and why.

**Opening the kitchen** — `app/billing/golive.py`:

```
ready_to_open = terms_accepted AND (paid OR trialling)
```

Both facts arrive by unrelated routes, minutes or days apart; whichever lands
second calls `open_if_ready`. ⚠️ **Terms are required on a trial too.** If it is
still shut, `why_not()` says which half is missing in words a rep can act on.

---

## 6. Handover

Two of the three worst incidents this product has had were an owner using a
control correctly while nobody understood what it did. Budget ten minutes.

- **The ordering bot switch.** While it is off, `handle_inbound` marks every
  message `ignored` and nobody answers anyone. ⚠️ **Order notifications keep
  going out** — `Notifier` is deliberately not gated on it (§66) — so it looks
  like the bot works for everyone except the person complaining. README §150
  lost 54 messages this way; §152 lost 92 four days later. If an owner ever says
  *"it replies to everyone but this one person"*, **check this switch first.**
- **The 10-minute conversation pause.** Set by `handle_echoes` when the owner is
  seen answering by hand, sliding, self-expiring. It is the only mechanism that
  silences **one diner** while everyone else is served. An owner who knows it
  exists recognises it; one who does not reports it as a bug.
- Staff sign-in, where orders appear, how to reach support, and a date in the
  diary to read the first week's numbers.

---

## 7. What to watch afterwards

Since README §151/§152 these have alert rules in `deploy/prometheus/alerts.yml`:

| Metric | Says |
|---|---|
| `nokvo_messages_gated_total{reason="bot_disabled"}` | diners writing in, bot switched off |
| `nokvo_messages_gated_total{reason="conversation_paused"}` | one conversation held too long |
| `nokvo_inbound_pending` | messages arriving and not draining |
| `nokvo_notifications_pending` | diners not being told anything |
| `nokvo_whatsapp_sends_total{outcome="error"}` | Meta refusing sends, by error code |
| `nokvo_flows_missing` | a tenant whose flows never provisioned |
| `nokvo_loop_heartbeat_seconds` | a background loop that has died |

⚠️ **NONE OF THEM REACH ANYBODY UNTIL `ALERT_EMAIL_TO` IS SET.** See §0.
