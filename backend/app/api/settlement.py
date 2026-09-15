"""A restaurant's settlement account, scoped exclusively by its session."""
from typing import Annotated
import logging

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.auth import CurrentUser
from app.core.audit import record
from app.core.db import get_session
from app.core.tenancy import RestaurantId
from app.models.restaurant import Restaurant
from app.schemas.settlement import BankDetailsIn, SettlementOut

log = logging.getLogger("nokvo.api.settlement")
router = APIRouter(prefix="/api/settlement", tags=["settlement"])
SessionDep = Annotated[AsyncSession, Depends(get_session)]
BANK_FIELDS = {"bank_account_number", "bank_ifsc", "bank_account_holder"}


def check_bank_change(restaurant: Restaurant, sent: dict) -> None:
    """A local edit cannot change an account already registered at Cashfree."""
    if restaurant.cashfree_vendor_id and any(
        field in sent and sent[field] != getattr(restaurant, field)
        for field in BANK_FIELDS
    ):
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            "This settlement account is already registered. Contact support "
            "to change it and verify the replacement before taking payments.",
        )


async def register_vendor(db: AsyncSession, restaurant) -> None:
    """Register this kitchen as a settlement destination, once it can be.

    ⚠️ **AFTER THE COMMIT, AND A FAILURE DOES NOT UNDO THE SAVE.** The bank
    details the operator just typed are worth keeping even if Cashfree is
    unreachable — losing them would mean retyping an account number, which is
    the single field in this form where a retype is a chance to make a typo
    that sends money to a stranger.

    ⚠️ AND A GATEWAY OUTAGE IS A 503, NOT A 500. §131 set that precedent when
    `consent_form` grew a network call: an onboarding step that fails because a
    third party is down must say so, because the answer is "try again shortly"
    rather than "something is broken here".
    """
    from app.billing import cashfree
    from app.orders import payments

    try:
        await payments.ensure_vendor(db, restaurant)
    except cashfree.NotConfigured:
        # No Cashfree credentials on this deployment. Onboarding still works;
        # `payments.enabled` keeps diner payments off without a vendor.
        log.info("no Cashfree credentials; restaurant %s has no vendor", restaurant.id)
    except cashfree.CashfreeError as exc:
        log.error("could not register vendor for %s: %s", restaurant.id, str(exc)[:200])
        # ⚠️ **CASHFREE'S OWN WORDS, NOT A PARAPHRASE.** `cashfree._call` keeps
        # the refusal verbatim precisely because it is addressed to whoever has
        # to fix it, and this handler used to throw that away — so an operator
        # whose restaurant NAME contained an apostrophe was told to "try again
        # in a moment", forever. The gateway names the field; we must pass that
        # on or the person holding the form cannot act.
        #
        # ⚠️ AND A REFUSAL IS NOT AN OUTAGE. A 4xx is a 400 to the caller: the
        # data is wrong and retrying changes nothing. Only an unreachable
        # gateway earns a 503 and the word "again".
        refused = exc.status_code is not None and 400 <= exc.status_code < 500
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST if refused
            else status.HTTP_503_SERVICE_UNAVAILABLE,
            (
                f"The details are saved, but the payment provider would not "
                f"accept this account: {exc}"
                if refused else
                "The details are saved, but the payment provider could not be "
                "reached just now. Try saving again in a moment — nothing has "
                "been lost."
            ),
        ) from exc



async def _restaurant(db: AsyncSession, restaurant_id: int) -> Restaurant:
    restaurant = await db.get(Restaurant, restaurant_id)
    if restaurant is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "restaurant not found")
    return restaurant


@router.get("", response_model=SettlementOut)
async def get_settlement(restaurant_id: RestaurantId, db: SessionDep) -> Restaurant:
    return await _restaurant(db, restaurant_id)


@router.patch("", response_model=SettlementOut)
async def update_settlement(
    body: BankDetailsIn, restaurant_id: RestaurantId, db: SessionDep,
    actor: CurrentUser,
) -> Restaurant:
    restaurant = await _restaurant(db, restaurant_id)
    sent = {key: value for key, value in body.model_dump(exclude_unset=True).items()
            if value is not None}
    check_bank_change(restaurant, sent)
    changes = {key: {"changed": True} for key, value in sent.items()
               if getattr(restaurant, key) != value}
    for key, value in sent.items():
        setattr(restaurant, key, value)
    if changes:
        record(db, actor=actor, action="restaurant.settlement_updated",
               target_type="restaurant", target_id=restaurant.id, detail=changes)
    await db.commit()
    # {} retries an already saved account; a gateway outage does not lose it.
    await register_vendor(db, restaurant)
    return restaurant
