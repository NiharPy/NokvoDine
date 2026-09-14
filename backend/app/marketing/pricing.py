"""What a campaign costs, and the floor it may never go under.

One message to one diner, at `settings.marketing_price_paise`. There is no
volume tier and no discount, for a reason that is Meta's rather than ours:
marketing messages have no volume pricing on the platform either, so a discount
here would come straight out of a margin that is already thin.

⚠️ **THE FLOOR IS THE POINT OF THIS MODULE.** Meta's India marketing rate is
₹0.8631, or **₹1.0185 landed** once 18% GST is added — and NOKVO has no GSTIN,
so none of that comes back as input credit. That rate has already moved once,
by about 10%, in a single step. A sale price living as a constant in code would
have kept selling at the old margin right through the rise, and the first sign
would have been an invoice.

So the price is configuration, the cost is configuration, and a quote below
cost is **refused rather than discounted**. Selling under the floor is not a
promotion — it is paying diners' message costs on a restaurant's behalf, at a
volume the restaurant chooses.
"""

from __future__ import annotations

from dataclasses import dataclass

from app.core.config import settings


class PriceRefused(Exception):
    """The rate card would sell at or below cost. Nothing is quoted."""


class NothingToSend(Exception):
    """The audience is empty. A campaign to nobody is not a campaign."""


#: Above this, a campaign is almost certainly a mistake rather than an
#: intention — a segment that matched everything, or a test with a real price
#: on it. Not a policy about how many diners a restaurant may have; a guard
#: against a single click costing five figures.
MAX_RECIPIENTS = 10_000


@dataclass(frozen=True, slots=True)
class Quote:
    recipients: int
    price_paise_each: int
    amount_paise: int

    @property
    def rupees(self) -> str:
        """For the console and for `productinfo` on the payment page."""
        whole, paise = divmod(self.amount_paise, 100)
        return f"₹{whole:,}.{paise:02d}"


def quote(recipients: int) -> Quote:
    """Price a campaign of this size, or refuse to.

    ⚠️ THE FLOOR IS CHECKED ON EVERY QUOTE, not once at boot. The price and the
    cost are both settings, so either can be changed on a running deployment by
    somebody who has only half the picture — and the half that matters is the
    one they are not editing.
    """
    price = int(settings.marketing_price_paise)
    floor = int(settings.marketing_cost_floor_paise)

    if price <= floor:
        raise PriceRefused(
            f"the configured price ({price} paise) is at or below Meta's landed "
            f"cost ({floor} paise); refusing to quote"
        )
    if recipients <= 0:
        raise NothingToSend("nobody in this audience has opted in")
    if recipients > MAX_RECIPIENTS:
        raise NothingToSend(
            f"{recipients:,} recipients is past the {MAX_RECIPIENTS:,} cap — "
            "narrow the segment, or ask NOKVO to raise it"
        )

    return Quote(
        recipients=recipients,
        price_paise_each=price,
        amount_paise=recipients * price,
    )


def margin_paise(price_paise: int | None = None) -> int:
    """What NOKVO keeps per message, before the gateway's cut.

    Reported rather than assumed — the console shows a restaurant the price and
    this is what the platform sees, which is the number that should be on a
    page somebody at NOKVO reads when Meta next changes theirs.
    """
    price = int(price_paise if price_paise is not None else settings.marketing_price_paise)
    return price - int(settings.marketing_cost_floor_paise)
