"""What a restaurant charges its diners beyond the menu — read and write shapes.

Money crosses this boundary as integer paise only, like every other schema
here. The fee amounts are read-only on purpose: they are commercial terms in a
signed agreement, not console settings, and a route that accepted them would
let a restaurant price NOKVO's own fee.
"""

from pydantic import BaseModel, ConfigDict


class PricingOut(BaseModel):
    """The fees, and who is paying them."""

    model_config = ConfigDict(from_attributes=True)

    #: Whether this kitchen is covering NOKVO's per-order fee instead of
    #: passing it to diners. The only writable field in this module.
    fee_borne_by_restaurant: bool

    #: ⚠️ READ-ONLY, AND SENT SO THE CONSOLE NEVER HARD-CODES ₹7.50. A number
    #: duplicated in the frontend is one that disagrees with the backend the
    #: day it changes — and this one appears in a pricing sheet a restaurant
    #: has signed, so the two disagreeing is a billing dispute rather than a
    #: cosmetic bug.
    delivery_platform_fee_paise: int

    #: The same, on an order the diner collects. Lower since §187, because a
    #: collection never reaches `app/delivery/`.
    #:
    #: ⚠️ **TWO FIELDS RATHER THAN ONE `platform_fee_paise`, AND THE RENAME IS
    #: THE POINT.** The old single field was the whole fee; an unqualified name
    #: carrying only the delivery figure is one a console would happily print
    #: on a collection, ₹2.50 wrong and looking exactly right. Each field now
    #: says which order it describes.
    takeaway_platform_fee_paise: int


class PricingIn(BaseModel):
    """The switch. One field, because only one thing here is the owner's to set."""

    fee_borne_by_restaurant: bool
