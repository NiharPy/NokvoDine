"""Is subscription billing actually wired up on this deployment?

    python -m app.billing.preflight            report, exit 0 always
    python -m app.billing.preflight --check    exit non-zero if it would not work

⚠️ THIS EXISTS BECAUSE THE FAILURES IT CATCHES ALL LOOK LIKE SOMETHING ELSE.
A wrong salt, a key paired with the wrong salt version, an un-allowlisted server
IP and an un-activated merchant account produce, respectively: `Invalid Hash.`,
`Invalid Hash.`, a timeout, and `Invalid Hash.` None of them names the problem,
and every one of them surfaces for the first time as a restaurant standing at a
checkout that will not complete.

⚠️ THE ONE LIVE CALL IT MAKES IS READ-ONLY AND CANNOT MOVE MONEY.
`verify_payment` on a txnid that cannot exist is a status query. It is safe to
run against a PRODUCTION account, from a deploy step, as often as you like —
which is the whole point, because the thing most worth testing from the
production server is whether the production server can reach Cashfree at all.

It deliberately does NOT try a checkout. Posting to `_payment` would create a
real payment session on a live merchant account and put a transaction nobody
intends in the dashboard, so the request hash stays unverifiable from here. It
shares `command_hash`'s key+salt with the command below, so a salt that works
here works there.

⚠️ AND IT NEVER PRINTS THE SALT. The failure it most often reports is "your
salt is wrong", which is exactly the moment somebody is tempted to echo it into
a terminal, a screenshot or a ticket.
"""

from __future__ import annotations

import asyncio
import sys

from app.billing import cashfree, payu
from app.core.config import settings

#: Cashfree's words for the two answers that mean something here. A rejected
#: credential and a missing order are the whole probe — see `run`. Matched
#: loosely because the exact wording is theirs to change, and a probe that
#: reported "unknown" on a reworded error would be worse than one that reads
#: broadly.
_AUTH_FAILED = "authentication failed"
_NOT_FOUND = "not found"

#: A transaction id no merchant could have used.
_PROBE = "nokvo-preflight-does-not-exist"


def _mask(secret: str) -> str:
    """Enough to tell two salts apart, not enough to use one."""
    if not secret:
        return "(unset)"
    return f"{secret[:2]}…{secret[-2:]} ({len(secret)} chars)"


async def run() -> tuple[bool, list[str]]:
    """Returns (ok, lines)."""
    if (
        payu.configured()
        and settings.payu_callback_token
        and not cashfree.configured()
        and (settings.is_production or settings.payu_mode == "live")
    ):
        out = [
            f"  environment       {settings.environment}",
            f"  PAYU_MODE         {settings.payu_mode}",
            f"  PAYU_KEY          {settings.payu_key or '(unset)'}",
            f"  salt              {_mask(settings.payu_salt)}",
            f"  callback token    {'set' if settings.payu_callback_token else '(unset)'}",
            f"  PUBLIC_BASE_URL   {settings.public_base_url or '(unset)'}",
            f"  checkout          {payu.checkout_url()}",
        ]
        problems = []
        if not settings.payu_callback_token:
            problems.append("PAYU_CALLBACK_TOKEN is unset; PayU callbacks cannot be recorded.")
        if not settings.public_base_url:
            problems.append("PUBLIC_BASE_URL is unset; there is no address for PayU to return to.")
        if settings.is_production and settings.payu_mode != "live":
            problems.append("production with PAYU_MODE=test would register test mandates.")
        if not settings.is_production and settings.payu_mode == "live":
            problems.append("development with PAYU_MODE=live could charge a real card.")
        if problems:
            return False, out + [f"  ✗ {problem}" for problem in problems]
        out.append("  ✓ PayU credentials are configured; webhook and live payment still need an end-to-end check.")
        return True, out
    out: list[str] = []
    mode = settings.cashfree_mode
    out.append(f"  environment       {settings.environment}")
    out.append(f"  CASHFREE_MODE     {mode}")
    out.append(f"  CASHFREE_APP_ID   {settings.cashfree_app_id or '(unset)'}")
    out.append(f"  secret key        {_mask(settings.cashfree_secret_key)}")
    out.append(f"  webhook secret    {_mask(settings.cashfree_webhook_secret)}")
    out.append(
        f"  callback token    {'set' if settings.billing_callback_token else '(unset)'}"
    )
    out.append(f"  PUBLIC_BASE_URL   {settings.public_base_url or '(unset)'}")
    out.append(f"  api               {cashfree.base_url()}")
    out.append("")

    problems: list[str] = []

    if not cashfree.configured():
        problems.append(
            "CASHFREE_APP_ID / CASHFREE_SECRET_KEY are unset. Subscriptions are "
            "inert: no mandate can be registered, so no restaurant can be "
            "onboarded at all."
        )
    if not settings.cashfree_webhook_secret:
        # ⚠️ ITS OWN CHECK, BECAUSE IT IS ITS OWN SECRET. The API credential
        # proves who WE are to Cashfree; this one proves a webhook is theirs.
        # A deployment with the first and not the second can take money and
        # never learn that it did.
        problems.append(
            "CASHFREE_WEBHOOK_SECRET is unset. Every webhook fails verification, "
            "so a completed payment would never be recorded."
        )
    if not settings.billing_callback_token:
        problems.append(
            "The billing callback token is unset. Both webhook routes refuse "
            "with 503, so a completed payment would never be recorded."
        )
    if not settings.public_base_url:
        problems.append(
            "PUBLIC_BASE_URL is unset. There is no address for Cashfree to "
            "return the owner to, and checkout refuses before taking money."
        )
    # ⚠️ BOTH DIRECTIONS. `app/core/deployment.py` refuses these at boot; repeated
    # here because a deploy step runs before anything boots.
    if settings.is_production and mode != "production":
        problems.append(
            "production with CASHFREE_MODE=sandbox. Mandates would register "
            "against sandbox.cashfree.com and collect nothing, which looks like "
            "success."
        )
    if not settings.is_production and mode == "production":
        problems.append(
            "development with CASHFREE_MODE=production. This process could "
            "charge a real card and register a real mandate against a real "
            "owner."
        )

    if not cashfree.configured():
        return False, out + ["REFUSING TO PROBE — no credentials."] + [
            f"  ✗ {p}" for p in problems
        ]

    # ⚠️ A READ OF SOMETHING THAT DOES NOT EXIST, WHICH IS THE WHOLE PROBE.
    # A 404 proves the credential was ACCEPTED and the account resolved; a 401
    # or 403 proves it was not. Nothing is created, so this is safe to run
    # against production — which is the property that makes it a deploy gate.
    out.append(f"  probing {cashfree.base_url()} (read-only) …")
    try:
        await cashfree.get_order(_PROBE)
    except cashfree.CashfreeError as exc:
        detail = str(exc)[:200]
        lowered = detail.lower()
        if _AUTH_FAILED in lowered or "authentication" in lowered:
            out.append(f"  ✗ Cashfree rejected the credentials: {detail}")
            problems.append(
                "Cashfree rejected the credentials. In order of likelihood: "
                "(1) the app id and secret are from different environments — a "
                "sandbox pair cannot talk to api.cashfree.com; (2) they are from "
                "different accounts; (3) the merchant account is not activated "
                "yet. It is NOT an allowlisting problem — that times out."
            )
            return False, out + [""] + [f"  ✗ {p}" for p in problems]
        if _NOT_FOUND in lowered or "does not exist" in lowered:
            # The good case: authenticated, and the order genuinely is not there.
            out.append("  ✓ Cashfree accepted the credentials")
        else:
            out.append(f"  ✗ could not reach Cashfree: {detail}")
            problems.append(
                "Cashfree did not answer. If this is the production server, ask "
                "whether its outbound IPs need allowlisting."
            )
            return False, out + [""] + [f"  ✗ {p}" for p in problems]
    else:
        # An order with that id actually existed, which would be remarkable.
        out.append("  ✓ Cashfree accepted the credentials")

    out.append("")
    out.append("  Proven: app id, secret, environment, and reachability.")
    out.append("  NOT proven by this command:")
    out.append("    · the webhook secret — needs a real Cashfree-signed payload")
    out.append("    · a charge — needs a live mandate")
    out.append("    · that Subscriptions is ENABLED on the account — ask Cashfree")

    if problems:
        return False, out + [""] + [f"  ✗ {p}" for p in problems]
    return True, out


def main() -> int:
    strict = "--check" in sys.argv
    ok, lines = asyncio.run(run())

    print("\nCashfree preflight\n")
    for line in lines:
        print(line)
    print()

    if ok:
        print("  OK — subscription billing can reach Cashfree on this deployment.\n")
        return 0
    print("  NOT READY — see above.\n")
    # ⚠️ Exits 0 without `--check`, so a human running it to LOOK at something
    # does not trip a shell's `set -e`. The deploy gate passes `--check`.
    return 1 if strict else 0


if __name__ == "__main__":
    raise SystemExit(main())
