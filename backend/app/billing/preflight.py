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
production server is whether the production server can reach PayU at all.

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

from app.billing import payu
from app.core.config import settings

#: PayU's answer when the hash does not check out. The same string for a wrong
#: salt, a v1/v2 mix-up and an inactive merchant key.
_BAD_HASH = "invalid hash"

#: A transaction id no merchant could have used.
_PROBE = "nokvo-preflight-does-not-exist"


def _mask(secret: str) -> str:
    """Enough to tell two salts apart, not enough to use one."""
    if not secret:
        return "(unset)"
    return f"{secret[:2]}…{secret[-2:]} ({len(secret)} chars)"


async def run() -> tuple[bool, list[str]]:
    """Returns (ok, lines)."""
    out: list[str] = []
    mode = settings.payu_mode
    out.append(f"  environment      {settings.environment}")
    out.append(f"  PAYU_MODE        {mode}")
    out.append(f"  PAYU_KEY         {settings.payu_key or '(unset)'}")
    out.append(f"  PAYU_SALT        {_mask(settings.payu_salt)}")
    out.append(f"  callback token   {'set' if settings.payu_callback_token else '(unset)'}")
    out.append(f"  PUBLIC_BASE_URL  {settings.public_base_url or '(unset)'}")
    out.append(f"  commands         {payu.POSTSERVICE[mode]}")
    out.append(f"  checkout         {payu.CHECKOUT[mode]}")
    out.append("")

    problems: list[str] = []

    if not payu.configured():
        problems.append(
            "PAYU_KEY / PAYU_SALT are unset. Subscriptions are inert: no mandate "
            "can be registered, so no restaurant can be onboarded at all."
        )
    if not settings.payu_callback_token:
        problems.append(
            "PAYU_CALLBACK_TOKEN is unset. Both webhook routes refuse with 503, "
            "so a completed payment would never be recorded."
        )
    if not settings.public_base_url:
        problems.append(
            "PUBLIC_BASE_URL is unset. There is no address for PayU to return "
            "the owner to, and checkout refuses before taking money."
        )
    # ⚠️ BOTH DIRECTIONS. `app/core/deployment.py` refuses these at boot; repeated
    # here because a deploy step runs before anything boots.
    if settings.is_production and mode != "live":
        problems.append(
            "production with PAYU_MODE=test. Mandates would register against "
            "test.payu.in and collect nothing, which looks like success."
        )
    if not settings.is_production and mode == "live":
        problems.append(
            "development with PAYU_MODE=live. This process could charge a real "
            "card and register a real mandate against a real owner."
        )

    if not payu.configured():
        return False, out + ["REFUSING TO PROBE — no credentials."] + [
            f"  ✗ {p}" for p in problems
        ]

    out.append(f"  probing {payu.POSTSERVICE[mode]} (read-only) …")
    try:
        body = await payu.verify_payment(_PROBE)
    except payu.PayUError as exc:
        detail = str(exc)[:200]
        out.append(f"  ✗ could not reach PayU: {detail}")
        problems.append(
            "PayU did not answer. If this is the production server, ask PayU "
            "whether its outbound IPs need allowlisting for info.payu.in."
        )
        return False, out + [""] + [f"  ✗ {p}" for p in problems]

    msg = str(body.get("msg") or "")
    if _BAD_HASH in msg.lower():
        out.append(f"  ✗ PayU said: {msg}")
        problems.append(
            "PayU rejected the hash. In order of likelihood: (1) this key is "
            "paired with a DIFFERENT SALT — PayU issues v1 and v2 per key and "
            "only one signs the classic postservice commands; (2) the key and "
            "salt are from different accounts; (3) the merchant account is not "
            "activated yet. It is NOT an allowlisting problem — that times out."
        )
        return False, out + [""] + [f"  ✗ {p}" for p in problems]

    out.append(f"  ✓ PayU accepted the hash: {msg or 'no message'}")
    out.append("")
    out.append("  Proven: key, salt, host, and network reachability.")
    out.append("  NOT proven by this command:")
    out.append("    · the reverse hash — needs a real PayU-signed response")
    out.append("    · pre_debit_SI / si_transaction — need a live mandate")
    out.append("    · that recurring is ENABLED on the account — ask PayU")

    if problems:
        return False, out + [""] + [f"  ✗ {p}" for p in problems]
    return True, out


def main() -> int:
    strict = "--check" in sys.argv
    ok, lines = asyncio.run(run())

    print("\nPayU preflight\n")
    for line in lines:
        print(line)
    print()

    if ok:
        print("  OK — subscription billing can reach PayU on this deployment.\n")
        return 0
    print("  NOT READY — see above.\n")
    # ⚠️ Exits 0 without `--check`, so a human running it to LOOK at something
    # does not trip a shell's `set -e`. The deploy gate passes `--check`.
    return 1 if strict else 0


if __name__ == "__main__":
    raise SystemExit(main())
