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

    # ------------------------------------------------------- dine-in (§220)
    #
    # ⚠️ **THE SWITCH ABOVE DOES NOT APPLY TO DINE-IN, AND THE CARD HAD NO WAY
    # TO SAY SO.** `app/cart/service.py` forces `borne = True` on a dine-in
    # round — "on dine-in there is no choice, which is a commercial term and
    # not a bug" — so an owner who picked "add it to the diner's bill" was
    # still paying the dine-in fee out of their payout, and nothing on the
    # screen mentioned dine-in at all. These three fields are what let it.

    #: NOKVO's fee on a dine-in SITTING. ⚠️ ONCE PER SITTING, NOT PER ROUND
    #: (§190) — three courses at one table are three orders and one fee, which
    #: is why the copy must not say "per order" about this one.
    dine_in_platform_fee_paise: int

    #: The subtotal a sitting has to clear before the fee is due at all —
    #: `DINE_IN_FEE_FROM_PAISE`. Sent for the same reason the figures above
    #: are: a threshold hard-coded in the console is one that disagrees with
    #: the backend the day it moves.
    dine_in_fee_from_paise: int

    #: Whether this kitchen serves tables. ⚠️ ON THE PAYLOAD SO THE CARD CAN
    #: STAY SILENT. A paragraph about dine-in fees on a delivery-only kitchen
    #: is noise that makes the paragraphs that DO apply harder to find — and
    #: the one about losing a choice you never had is actively confusing.
    dine_in_enabled: bool


class PricingIn(BaseModel):
    """The switch. One field, because only one thing here is the owner's to set."""

    fee_borne_by_restaurant: bool
