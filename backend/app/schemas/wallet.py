"""What the console sees of a delivery wallet, and what it may send."""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field

from app.models.wallet import MIN_TOPUP_PAISE, TopupStatus, WalletEntryKind


class WalletEntryOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    kind: WalletEntryKind
    #: Signed, as stored. The console renders the sign rather than inferring it
    #: from `kind`, so the two can never be shown disagreeing.
    amount_paise: int
    balance_after_paise: int
    delivery_id: int | None = None
    note: str | None = None
    created_at: datetime


class WalletOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    balance_paise: int
    #: Below the warning threshold. Computed server-side so the console and the
    #: notifier cannot disagree about when a wallet is running out.
    low: bool
    low_balance_warned_at: datetime | None = None
    #: The most recent movements, newest first.
    entries: list[WalletEntryOut] = Field(default_factory=list)


class TopupIn(BaseModel):
    """⚠️ THE MINIMUM IS ENFORCED HERE AND THE CONSTANT LIVES ON THE MODEL.

    `ge=` reads `MIN_TOPUP_PAISE` rather than repeating 50000, so the floor
    cannot drift between the validator, the console and the tests — and a floor
    that drifted downward would let a restaurant onto the prepaid model with
    less than one delivery in the wallet.
    """

    amount_paise: int = Field(ge=MIN_TOPUP_PAISE)


class TopupOut(BaseModel):
    """What the browser needs to open Razorpay Checkout.

    ⚠️ THE KEY *ID* ONLY. It is public by design — it identifies the merchant
    in the checkout script. The secret never leaves the server, and nothing
    here would be dangerous in a page source.
    """

    razorpay_order_id: str
    razorpay_key_id: str
    amount_paise: int


class AdjustIn(BaseModel):
    """A staff correction, in either direction.

    `note` is required and non-empty: an unexplained adjustment is the row
    nobody can account for a year later.
    """

    amount_paise: int
    note: str = Field(min_length=1, max_length=500)


class TopupRow(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    amount_paise: int
    status: TopupStatus
    created_at: datetime
