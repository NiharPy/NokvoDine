"""How a WhatsApp connection is described to a console.

Lives in `schemas/` rather than beside a route because BOTH consoles serialize
it: the merchant's own connection page and the staff console's restaurant list.
One serializer, not two — a second is a second place to forget that a
credential must not be in it.

`connection_out()` builds the model FIELD BY FIELD from the ORM row, never
`from_attributes`. That is the whole protection: `whatsapp_accounts` carries
`credentials_encrypted`, and a serializer that walks the row automatically
would start emitting any column added later. This one can only emit what
somebody typed out.
"""

from __future__ import annotations

from pydantic import BaseModel

from app.models.whatsapp import WhatsAppAccount


class ConnectionOut(BaseModel):
    connected: bool
    status: str
    provider: str
    onboarding_method: str

    # Meta identity, for the console to display. `waba_id` and
    # `phone_number_id` are identifiers, not secrets — they appear in every
    # webhook payload — but the access token they authorise never leaves the
    # server.
    waba_id: str | None = None
    phone_number_id: str | None = None
    display_phone_number: str | None = None
    verified_name: str | None = None

    quality_rating: str | None = None
    messaging_limit: str | None = None

    signup_url: str | None = None
    subscription_verified: bool = False
    portable: bool = False
    last_error: str | None = None

    went_live_at: str | None = None

    # ⚠️ THE OWNER'S OWN KILL SWITCH — see `WhatsAppAccount.bot_enabled`. True
    # (talking) when there is no account row: onboarding has not reached
    # WhatsApp yet, so nothing has been turned off.
    bot_enabled: bool = True


def connection_out(account: WhatsAppAccount | None) -> ConnectionOut:
    if account is None:
        return ConnectionOut(
            connected=False,
            status="not_connected",
            provider="",
            onboarding_method="",
        )
    return ConnectionOut(
        connected=account.is_active,
        status=account.status.value,
        provider=account.provider.value,
        onboarding_method=account.onboarding_method.value,
        waba_id=account.waba_id,
        phone_number_id=account.phone_number_id,
        display_phone_number=account.display_phone_number,
        verified_name=account.verified_name,
        quality_rating=account.quality_rating,
        messaging_limit=account.messaging_limit,
        # Only offered while it is still usable. A dead link presented as a
        # working one is worse than none: the restaurant clicks it, lands on an
        # error, and concludes the product is broken.
        signup_url=(
            account.embed_link
            if account.embed_link and not account.is_active
            else None
        ),
        subscription_verified=account.subscription_verified_at is not None,
        portable=account.is_portable,
        last_error=account.last_error,
        went_live_at=account.went_live_at.isoformat() if account.went_live_at else None,
        bot_enabled=account.bot_enabled,
    )
