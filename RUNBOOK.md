# NOKVO Dine — App Review demo & screencast runbook

Working WhatsApp restaurant ordering agent, built to be recorded for Meta App
Review on **NOKVO Dine (`1380264684311808`)**.

The agent genuinely works — it is not a mockup. Everything the reviewer sees is
real software handling real WhatsApp messages.

---

## What's here

| File | Role |
|---|---|
| `webhook.py` | Receives Meta webhooks, routes to the agent, dispatches replies |
| `agent.py` | Conversation, cart, deterministic pricing, opt-out |
| `whatsapp_api.py` | Cloud API client — text, interactive lists, reply buttons |
| `model_router.py` | ModelRouter → QwenProvider seam; optional |
| `menu.json` | Demo restaurant: Spice Route Kitchen |
| `simulate.py` | Offline conversation runner — no credentials needed |
| `send.sh` | Bare cURL send, kept as the minimal fallback demo |

Python standard library only. Nothing to install.

---

## Rehearse offline first

```bash
cd ~/Desktop/NokvoDine
python3 simulate.py        # scripted demo conversation
python3 simulate.py -i     # interactive, type your own
```

No Meta credentials required. Use this to learn the flow before you spend a
24-hour token.

---

## Go live

**1. Credentials** — App Dashboard → WhatsApp → API Setup

- Copy the **Phone number ID**.
- Under **To**, add your WhatsApp number as a test recipient and confirm the
  code. Skip this and every send fails with error `131030`.
- Generate the **temporary access token** (24-hour life).

```bash
cp .env.example .env
$EDITOR .env
```

**2. Start the agent**

```bash
set -a; . ./.env; set +a
python3 webhook.py
```

**3. Tunnel** — second terminal:

```bash
ngrok http 8080
```

**4. Register the webhook** — App Dashboard → WhatsApp → Configuration → Edit

- Callback URL: `https://<ngrok-url>/webhook`
- Verify token: exactly your `WHATSAPP_VERIFY_TOKEN`
- **Verify and save** → the terminal prints `WEBHOOK VERIFIED BY META`
- Then **Manage** → tick the **`messages`** field

That last click is separate from saving the URL, and missing it is the single
most common reason nothing inbound arrives.

**5. Dry run the whole conversation off camera.** Then restart `webhook.py` to
clear session state and scrollback.

---

## Recording

Screen and phone in one frame, one continuous take, terminal font ~16pt.

| # | You do | Reviewer sees |
|---|---|---|
| 1 | Show API Setup, phone number ID visible | The sending number |
| 2 | Show Configuration with `messages` subscribed | The app is wired to receive |
| 3 | From your phone, send `hi` to the test number | Diner-initiated contact — this is the opt-in evidence |
| 4 | Terminal | `INBOUND MESSAGE FROM DINER`, then the agent's replies |
| 5 | Phone | Welcome message and the interactive category list |
| 6 | Send *"what's good for two people, something vegetarian?"* | Three vegetarian recommendations |
| 7 | Tap **Paneer Butter Masala** | Spice buttons — Mild / Medium / Hot |
| 8 | Tap **Medium** | Added, running total ₹396 |
| 9 | Send *"add garlic naan"* | Added, total ₹480 |
| 10 | Send *"how long does delivery take?"* | FAQ answer |
| 11 | Tap **Checkout** | Itemised bill: ₹420 + ₹21 GST + ₹39 delivery = ₹480 |
| 12 | Tap **Place order** | Order number, confirmation, NOKVO Dine discovery nudge |
| 13 | Send `STOP` | Opt-out acknowledged |
| 14 | Send anything else | Terminal shows the message received and **no reply sent** |

Steps 3, 12, and 14 are what the reviewer is actually assessing: contact is
diner-initiated, the app does what you described, and opt-out is genuinely
honoured. Step 14 is worth the extra fifteen seconds — very few submissions
demonstrate opt-out working, and it directly evidences the policy compliance
you attest to on the form.

Caption each step on screen. Reviewers often watch muted.

---

## Design notes worth stating in the submission

**The model never touches money.** Prices, cart totals, GST, delivery fees, and
minimum-order checks are integer paise arithmetic in `agent.py`. `model_router.py`
only classifies intent. If Qwen is unreachable the agent falls back to keyword
matching and keeps taking orders.

**Duplicate webhooks are suppressed.** Meta retries any delivery it doesn't get
a fast 200 for. `webhook.py` acks first, then processes, and drops message IDs
it has already handled — without this a retry means duplicate replies and
duplicate cart lines.

**Signature verification is built in.** Set `WHATSAPP_APP_SECRET` and every
payload is checked against `X-Hub-Signature-256`.

---

## If something breaks

| Symptom | Cause |
|---|---|
| Verification fails | Token mismatch, or ngrok not running |
| `HTTP 401` | Temporary token expired — regenerate |
| Error `131030` | Recipient not added and confirmed as a test number |
| Error `131047` | Outside the 24-hour window — have the diner message you first |
| Sends succeed, phone silent | Wrong `WHATSAPP_RECIPIENT` — country code, digits only, no `+` |
| Nothing inbound | `messages` field not subscribed under Configuration → Manage |
| ngrok URL changed | Free ngrok rotates on restart — re-save the callback URL |
| Interactive message rejected | Meta's length limits; `whatsapp_api.py` truncates, but check custom menu text |

---

## Before submitting

The app still needs, from the earlier review of `1380264684311808`:

- [ ] Privacy policy URL — **blocks submission**, currently null
- [ ] App icon (1024×1024)
- [ ] Verified contact email
- [ ] Category changed from `ALL`
- [ ] Data deletion URL
- [ ] Data Use Checkup completed
- [ ] `catalog_management` removed from the submission unless you're committed
      to WhatsApp Catalog product messages

The API calls made during recording also satisfy the **required API test calls**
check on the submission form.
