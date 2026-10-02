"""What a restaurant charges its diners beyond the menu — read and write shapes.

Money crosses this boundary as integer paise only, like every other schema
here. The fee amount is read-only on purpose: `SERVICE_CHARGE_PAISE` is a
commercial term in a signed agreement, not a console setting, and a route that
accepted it would let a restaurant price NOKVO's own fee.
"""

from pydantic import BaseModel, ConfigDict


class PricingOut(BaseModel):
    """The fee, and who is paying it."""

    model_config = ConfigDict(from_attributes=True)

    #: Whether this kitchen is covering NOKVO's per-order fee instead of
    #: passing it to diners. The only writable field in this module.
    fee_borne_by_restaurant: bool

    #: ⚠️ READ-ONLY, AND SENT SO THE CONSOLE NEVER HARD-CODES ₹7.50. A number
    #: duplicated in the frontend is one that disagrees with the backend the
    #: day it changes — and this one appears in a pricing sheet a restaurant
    #: has signed, so the two disagreeing is a billing dispute rather than a
    #: cosmetic bug.
    platform_fee_paise: int


class PricingIn(BaseModel):
    """The switch. One field, because only one thing here is the owner's to set."""

    fee_borne_by_restaurant: bool
