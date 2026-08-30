"""Attach a courier account to a restaurant, or take one out of rotation.

    python -m app.couriers list
    python -m app.couriers attach harish --provider uber_direct \
        --customer-id b7c2… --radius-km 25
    python -m app.couriers enable harish --provider uber_direct
    python -m app.couriers disable harish --provider uber_direct
    python -m app.couriers probe harish --provider uber_direct

THE SAME TRUST BOUNDARY AS `app/promote.py`. There is no console UI for this
yet (README §50), so credentials go in through somebody with database access —
who could already write the row directly. This grants nothing they did not
have; it just encrypts correctly and refuses the mistakes.

⚠️ SECRETS ARE NEVER COMMAND-LINE ARGUMENTS. A client secret passed as one is
in `~/.zsh_history` and in `ps` output for as long as the process runs, which
is exactly how a credential outlives the person who typed it. `attach` reads
the client id and secret from the environment:

    UBER_CLIENT_ID=… UBER_CLIENT_SECRET=… python -m app.couriers attach harish \
        --provider uber_direct --customer-id … --radius-km 25

The customer id is not a secret — it is an account identifier Uber puts in
every URL — so it stays a flag where it is readable in the command that used
it. Same distinction `promote.py` draws about passwords.

⚠️ ATTACHING DOES NOT ENABLE. `courier_accounts.enabled` defaults to False and
`attach` leaves it that way unless `--enable` is passed, because an account
that exists is not one a restaurant has agreed to use — the distinction
`whatsapp_accounts.status` draws between connected and live. `probe` is there
so credentials can be proven against the real API before any diner's order
depends on them.
"""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
from datetime import UTC, datetime, timedelta

from sqlalchemy import select

from app.core import crypto
from app.core.db import SessionLocal
from app.delivery import registry
from app.delivery.base import Address, Coverage
from app.models.delivery import CourierAccount, CourierProvider
from app.models.restaurant import Restaurant

#: Which environment variable holds what, per provider. A dict rather than an
#: `if` so that adding Porter is a row here and a client in `app/delivery/`.
CREDENTIAL_ENV: dict[CourierProvider, dict[str, str]] = {
    CourierProvider.uber_direct: {
        "client_id": "UBER_CLIENT_ID",
        "client_secret": "UBER_CLIENT_SECRET",
    },
    CourierProvider.pidge: {
        "username": "PIDGE_USERNAME",
        "password": "PIDGE_PASSWORD",
    },
    # Shadowfax issues a static token by email — there is no OAuth exchange and
    # nothing to refresh, so the token IS the credential.
    CourierProvider.shadowfax: {"api_token": "SHADOWFAX_API_TOKEN"},
}


async def _restaurant(db, slug: str) -> Restaurant:
    row = (
        await db.execute(select(Restaurant).where(Restaurant.slug == slug))
    ).scalar_one_or_none()
    if row is None:
        sys.exit(f"no restaurant with slug {slug!r}")
    return row


async def _account(db, restaurant_id: int, provider: CourierProvider):
    return (
        await db.execute(
            select(CourierAccount).where(
                CourierAccount.restaurant_id == restaurant_id,
                CourierAccount.provider == provider,
            )
        )
    ).scalar_one_or_none()


# --------------------------------------------------------------- commands


async def cmd_list(args) -> None:
    async with SessionLocal() as db:
        rows = (
            await db.execute(
                select(CourierAccount, Restaurant)
                .join(Restaurant, Restaurant.id == CourierAccount.restaurant_id)
                .order_by(Restaurant.slug)
            )
        ).all()

        if not rows:
            print("no courier accounts")
            return

        for account, restaurant in rows:
            state = "enabled" if account.enabled else "disabled"
            if account.circuit_open(now=datetime.now(UTC)):
                state += f", circuit open until {account.circuit_open_until:%H:%M}"
            # The bundle is decrypted only to report WHICH keys are present.
            # No value is ever printed — a CLI that echoes a secret is a secret
            # in a scrollback buffer.
            try:
                keys = sorted(
                    (crypto.decrypt_json(account.credentials_encrypted) or {}).keys()
                )
            except crypto.CredentialsUnavailable:
                keys = ["<unreadable: wrong key>"]
            print(
                f"{restaurant.slug:<24} {account.provider.value:<14} {state}\n"
                f"    coverage: {account.coverage or 'unset (asks the provider)'}\n"
                f"    credentials: {', '.join(keys) or 'none'}"
            )


async def cmd_attach(args) -> None:
    provider = CourierProvider(args.provider)
    wanted = CREDENTIAL_ENV.get(provider)
    if wanted is None:
        sys.exit(f"{provider.value} has no client in app/delivery/ yet")

    if not crypto.configured():
        # Fail closed, the rule `app/core/crypto.py:14-17` sets: an unset key
        # means refuse, never plaintext.
        sys.exit("CREDENTIALS_KEY is unset — refusing to store credentials")

    credentials: dict = {}
    if args.customer_id:
        # Uber's account identifier, in every URL it builds. Pidge has no
        # equivalent — the login itself identifies the channel.
        credentials["customer_id"] = args.customer_id
    if getattr(args, "staging", False):
        # Shadowfax's staging host is a separate environment with its own token,
        # not a mode on production. On the account for the same reason
        # `test_mode` is: the row has to say which one it was.
        credentials["staging"] = True
    if args.test_mode:
        # Stored ON THE ACCOUNT, not in an env var, so the row says what it is.
        # Nobody should have to reconstruct months later whether a given
        # restaurant's deliveries were simulated.
        credentials["test_mode"] = True
    for field, env in wanted.items():
        value = os.environ.get(env)
        if not value:
            sys.exit(f"{env} is unset — see the module docstring")
        credentials[field] = value

    coverage: dict = {}
    if args.radius_km:
        coverage = {"radius_km": args.radius_km}
    # Pidge's create-order requires the sender's city, state and pincode, and
    # `restaurants` has no such columns — see `app/delivery/pidge.py:_sender`.
    for field in ("city", "state", "pincode"):
        value = getattr(args, field, None)
        if value:
            coverage[field] = value

    # ⚠️ THE RATE CARD IS NOT A SECRET — it is a negotiated price, and it belongs
    # where somebody can read it back and check it against the contract.
    # `app/delivery/shadowfax.py` explains why this provider is priced from a
    # table rather than an endpoint: it publishes no quote API at all.
    card = {
        key: getattr(args, f"rate_card_{key}")
        for key in ("base_paise", "base_km", "per_km_paise",
                    "min_paise", "max_km", "road_factor")
        if getattr(args, f"rate_card_{key}", None) is not None
    }
    if card:
        if provider is not CourierProvider.shadowfax:
            # Every other provider quotes for itself. A rate card stored against
            # one would be silently ignored, which is worse than refusing it.
            sys.exit(f"--rate-card-* applies to shadowfax, not {provider.value}")
        if "base_paise" not in card or "per_km_paise" not in card:
            sys.exit("a rate card needs at least --rate-card-base-paise and "
                     "--rate-card-per-km-paise")
        coverage["rate_card"] = card
    elif provider is CourierProvider.shadowfax:
        # Not fatal: book() and track() work without it, and an account may be
        # attached before the pricing is agreed. But it will never win a quote,
        # and finding that out from silence is how a courier looks broken.
        print("    ⚠️  no rate card — shadowfax will DECLINE every quote until "
              "one is set (--rate-card-base-paise / --rate-card-per-km-paise)")

    async with SessionLocal() as db:
        restaurant = await _restaurant(db, args.slug)

        if args.radius_km:
            if restaurant.latitude is None or restaurant.longitude is None:
                # `covers()` measures from the kitchen. Without coordinates it
                # returns `unquotable` for everything and this courier is never
                # asked — which looks exactly like "the router doesn't work".
                sys.exit(
                    f"{restaurant.slug} has no coordinates, so a radius would "
                    "never match. Set latitude/longitude first, or attach "
                    "without --radius-km to let the provider decide coverage."
                )
            coverage["latitude"] = restaurant.latitude
            coverage["longitude"] = restaurant.longitude

        account = await _account(db, restaurant.id, provider)
        if account is None:
            account = CourierAccount(
                restaurant_id=restaurant.id, provider=provider, enabled=False
            )
            db.add(account)

        # REPLACED WHOLE, not merged. A cached OAuth token from the previous
        # credentials is worthless against new ones, and carrying it over would
        # mean the first request after a rotation replays a dead token.
        account.credentials_encrypted = crypto.encrypt_json(credentials)
        account.coverage = coverage
        account.consecutive_failures = 0
        account.circuit_open_until = None
        if args.enable:
            account.enabled = True

        await db.commit()
        print(
            f"{restaurant.slug}: {provider.value} credentials stored "
            f"({'enabled' if account.enabled else 'DISABLED — run enable, or probe first'})"
            + ("  [TEST MODE — simulated couriers]" if args.test_mode else "")
        )
        if coverage:
            print(f"    coverage: {coverage}")


async def _set_enabled(args, value: bool) -> None:
    provider = CourierProvider(args.provider)
    async with SessionLocal() as db:
        restaurant = await _restaurant(db, args.slug)
        account = await _account(db, restaurant.id, provider)
        if account is None:
            sys.exit(f"{restaurant.slug} has no {provider.value} account")
        account.enabled = value
        if value:
            # A courier switched back on starts with a clean record. The
            # breaker's whole point is a recent streak, and an operator turning
            # it on has more information than the last three failures do.
            account.consecutive_failures = 0
            account.circuit_open_until = None
        await db.commit()
        print(f"{restaurant.slug}: {provider.value} "
              f"{'enabled' if value else 'disabled'}")


async def cmd_enable(args) -> None:
    await _set_enabled(args, True)


async def cmd_disable(args) -> None:
    await _set_enabled(args, False)


async def cmd_probe(args) -> None:
    """Prove the stored credentials against the real API. READ ONLY.

    Authenticates and asks for one quote. It does NOT book — a probe that
    dispatches a real courier is not a probe.
    """
    provider = CourierProvider(args.provider)
    async with SessionLocal() as db:
        restaurant = await _restaurant(db, args.slug)
        account = await _account(db, restaurant.id, provider)
        if account is None:
            sys.exit(f"{restaurant.slug} has no {provider.value} account")

        courier = registry.build_courier(account)
        if courier is None or not courier.configured:
            sys.exit("credentials are unreadable or incomplete")

        pickup = Address(
            line=args.pickup or restaurant.delivery_area or restaurant.name,
            latitude=restaurant.latitude,
            longitude=restaurant.longitude,
            name=restaurant.name,
            phone=restaurant.whatsapp_phone,
        )
        dropoff = Address(
            line=args.dropoff,
            latitude=args.dropoff_lat,
            longitude=args.dropoff_lng,
            phone=args.phone,
            # Pidge reports `unquotable` without these; Uber ignores them.
            city=args.dropoff_city,
            state=args.dropoff_state,
            postal=args.dropoff_pincode,
        )

        # Quoted even when coverage says no, ON PURPOSE. This is the one place
        # you can see what a radius is costing you — a courier that would
        # happily take the journey, excluded locally before it was ever asked.
        # Tuning `--radius-km` without that number is guessing.
        coverage = courier.covers(pickup, dropoff)
        print(f"coverage: {coverage.value}")
        if coverage is not Coverage.yes:
            print(
                "    ^ declined locally, before any call. The quote below is "
                "what this account WOULD have charged."
            )
        quote = await courier.quote(
            pickup,
            dropoff,
            pickup_ready_at=datetime.now(UTC)
            + timedelta(minutes=restaurant.prep_time_minutes or 0),
            order_value_paise=args.order_value_paise,
        )
        if quote is None:
            print("declined — no quote for that journey")
        else:
            # Not every provider reports both legs: Pidge's drop ETA came back
            # null (and its `drop_min` was negative, so it is not used at all).
            # Printing "0 min to the door" would read as a fact.
            to_door = (
                f"{quote.dropoff_eta_minutes:.0f} min to the door"
                if quote.dropoff_eta_minutes
                else "no drop ETA"
            )
            to_kitchen = (
                f"{quote.pickup_eta_minutes:.0f} min to the kitchen"
                if quote.pickup_eta_minutes is not None
                else "no pickup ETA reported"
            )
            network = (quote.raw or {}).get("network")
            print(
                f"fee: {quote.fee_paise} paise | "
                f"{to_kitchen} | {to_door}"
                + (f" | via {network}" if network else "")
            )

        # A probe that refreshed the token must save it, or the next real
        # request pays for the exchange again.
        if registry.persist_credentials(account, courier):
            await db.commit()
            print("cached OAuth token refreshed and stored")


def main() -> None:
    parser = argparse.ArgumentParser(prog="python -m app.couriers")
    subs = parser.add_subparsers(dest="command", required=True)

    subs.add_parser("list", help="every courier account, with no secrets")

    def _common(sub):
        sub.add_argument("slug", help="restaurant slug")
        sub.add_argument(
            "--provider",
            default=CourierProvider.uber_direct.value,
            choices=[p.value for p in CourierProvider],
        )
        return sub

    attach = _common(subs.add_parser("attach", help="store credentials"))
    attach.add_argument("--customer-id", help="uber only; not a secret")
    attach.add_argument(
        "--radius-km",
        type=float,
        help="serve this far from the kitchen; omitted means ask the provider",
    )
    attach.add_argument(
        "--enable", action="store_true", help="switch it on immediately"
    )
    attach.add_argument("--city", help="pickup city (pidge requires it)")
    attach.add_argument("--state", help="pickup state (pidge requires it)")
    attach.add_argument("--pincode", help="pickup pincode (pidge requires it)")
    attach.add_argument(
        "--staging",
        action="store_true",
        help="shadowfax only; use dale.staging.shadowfax.in with a staging token",
    )
    for flag, kind, helptext in (
        ("base-paise", int, "flat fare covering the first --rate-card-base-km"),
        ("base-km", float, "kilometres included in the base fare"),
        ("per-km-paise", int, "paise per kilometre beyond the base"),
        ("min-paise", int, "floor, whatever the distance works out to"),
        ("max-km", float, "decline journeys longer than this"),
        ("road-factor", float,
         "multiply straight-line km by this (~1.4 in Hyderabad) — the rate "
         "card is written against ROAD distance, and this is what converts it"),
    ):
        attach.add_argument(
            f"--rate-card-{flag}", type=kind,
            help=f"shadowfax rate card: {helptext}",
        )
    attach.add_argument(
        "--test-mode",
        action="store_true",
        help="simulate couriers (Uber robo courier); no human is dispatched",
    )

    _common(subs.add_parser("enable"))
    _common(subs.add_parser("disable"))

    probe = _common(subs.add_parser("probe", help="authenticate and quote once"))
    probe.add_argument("--dropoff", required=True, help="a real address to price")
    probe.add_argument("--dropoff-lat", type=float)
    probe.add_argument("--dropoff-lng", type=float)
    probe.add_argument("--pickup", help="override the kitchen's address line")
    probe.add_argument("--phone", default="+919000000000")
    probe.add_argument("--dropoff-city")
    probe.add_argument("--dropoff-state")
    probe.add_argument("--dropoff-pincode")
    probe.add_argument("--order-value-paise", type=int, default=50_000)

    args = parser.parse_args()
    asyncio.run(
        {
            "list": cmd_list,
            "attach": cmd_attach,
            "enable": cmd_enable,
            "disable": cmd_disable,
            "probe": cmd_probe,
        }[args.command](args)
    )


if __name__ == "__main__":
    main()
