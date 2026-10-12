"""Restaurant — the tenant.

Every other row in the console hangs off one of these. Fields mirror the
top-level keys of `menu.json`, which is what seeds it.
"""

import enum
from datetime import UTC, datetime, time

from sqlalchemy import (
    Index,
    BigInteger,
    Boolean,
    DateTime,
    Enum,
    Float,
    Integer,
    Numeric,
    String,
    Time,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.db import Base, JSONColumn


BUSINESS_TYPE_COMPANY = "company"
BUSINESS_TYPE_SOLE_PROPRIETOR = "sole_proprietor"
BUSINESS_TYPES = (BUSINESS_TYPE_COMPANY, BUSINESS_TYPE_SOLE_PROPRIETOR)


#: The GST rate every restaurant on the platform charges: 5%.
#:
#: ⚠️ ONE RATE, NOT A PER-RESTAURANT CHOICE, and the column stays a column
#: anyway. Restaurant supply under GST is 5% without input tax credit, so the
#: onboarding wizard no longer asks — a rep typing a rate is a rep who can typo
#: one onto a filed tax invoice. It remains settable through `PATCH
#: /api/admin/restaurants/{id}` because a real exception (a different
#: registration, a rate change) must be fixable without a deployment, and
#: because `invoices.tax_rate_percent` snapshots whatever was true at issue
#: time regardless.
#:
#: ⚠️ THE DEFAULT USED TO BE 0, WHICH IS WHY THIS IS A COLUMN DEFAULT AND NOT A
#: LITERAL IN THE CONSOLE. Simply deleting the input would have created every
#: new restaurant on 0% tax — silently, and visibly only on a diner's bill.
GST_RATE = 0.05

#: The most a restaurant may charge PER KILOMETRE for its own delivery
#: person: ₹10/km.
#:
#: ONE DEFINITION, because this number appears in three places that must agree —
#: the Pydantic field that validates a PATCH, the console's input, and the tests.
#: Three literals would drift, and the one that drifted upward would be a real
#: charge on a real diner.
#:
#: ⚠️ IT REPLACED A ₹30 CAP ON A FLAT FEE (README §146), AND THE TWO BOUND
#: DIFFERENT THINGS. ₹30 was the most a diner could ever pay for delivery;
#: ₹10/km is the most each kilometre may cost, and what a diner pays is that
#: rate times the distance. `Restaurant.delivery_radius_km` is what bounds the
#: bill now — a kitchen that delivers 8 km at the cap charges ₹80 — which is
#: why the console states the radius next to the rate.
SELF_DELIVERY_PER_KM_CAP_PAISE = 1_000


class FulfilmentModes(str, enum.Enum):
    """Which ways one restaurant will hand food over.

    ⚠️ **NOT THE SAME TYPE AS `FulfilmentMode` ON AN ORDER, AND THE NAMES ARE
    DELIBERATELY ONE LETTER APART BECAUSE THE IDEAS ARE ONE STEP APART.** This
    is a restaurant's OFFER — what a diner may be given the choice of. That one
    is a diner's ANSWER, frozen onto a cart and then an order. Collapsing them
    into a single enum would make `both` a legal value for an order, which is
    not a thing an order can be.
    """

    delivery_only = "delivery_only"
    takeaway_only = "takeaway_only"
    both = "both"

    def asks(self) -> bool:
        """Whether a diner here has a choice worth being asked about."""
        return self is FulfilmentModes.both


class Restaurant(Base):
    __tablename__ = "restaurants"

    __table_args__ = (
        # ⚠️ WHAT THE MARKETPLACE'S RADIUS SEARCH LEADS WITH. Candidates for
        # `/dine` are found by a bounding box on these two columns before any
        # exact distance is computed, on the busiest read path in the product
        # and the only one with no login in front of it. See README §64 and
        # `app/discovery/market.py`.
        Index("ix_restaurants_coords", "latitude", "longitude"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    slug: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    name: Mapped[str] = mapped_column(String(120))
    business_type: Mapped[str] = mapped_column(
        String(32), default=BUSINESS_TYPE_COMPANY
    )
    cuisine: Mapped[str | None] = mapped_column(String(80))
    hours: Mapped[str | None] = mapped_column(String(80))
    delivery_area: Mapped[str | None] = mapped_column(String(200))

    # Integer paise. See README §5 — never floats.
    delivery_fee_paise: Mapped[int] = mapped_column(BigInteger, default=0)
    min_order_paise: Mapped[int] = mapped_column(BigInteger, default=0)

    #: WHO ABSORBS THE DIFFERENCE BETWEEN THIS FEE AND A COURIER'S PRICE.
    #:
    #: False (the default, and README §51's rule): the diner pays what the
    #: courier actually quoted, and is asked to confirm when that is more than
    #: the cart showed. Honest, and the fee tracks distance.
    #:
    #: True: the diner pays `delivery_fee_paise`, full stop, and the RESTAURANT
    #: absorbs the rest. This is what a ₹45 delivery fee means in a city where
    #: the cheapest measured quote is ₹93 — it is a subsidy, deliberately
    #: taken, not a price anybody found.
    #:
    #: ⚠️ NOTHING IS HIDDEN BY THIS. `deliveries.quoted_fee_paise` still records
    #: what the diner was billed and `booked_fee_paise` what the courier
    #: charged, so the gap between them IS the subsidy, per order, already on
    #: the console. A flat fee that quietly cost ₹113 an order would be the
    #: thing worth fearing here; this makes it countable.
    flat_delivery_fee: Mapped[bool] = mapped_column(Boolean, default=False)

    #: ⚠️ THE DELIVERY ROUTER IS OFF FOR THIS RESTAURANT. Their own rider
    #: carries the food, so no courier is quoted, none is booked, and no
    #: `deliveries` row is written at all.
    #:
    #: NOT THE SAME THING AS `flat_delivery_fee`, and confusing the two would be
    #: expensive. A flat fee still routes: a courier is chosen by price at
    #: booking time and the restaurant absorbs the difference. This turns the
    #: machinery off — there is nobody to absorb a difference from, because
    #: there is no third party involved.
    #:
    #: It is deliberately a restaurant-level switch rather than a per-order one.
    #: A kitchen either has a delivery person on shift or it does not, and a
    #: setting that changed per order would have to be answered by somebody
    #: mid-service.
    #:
    #: ⚠️ **DEFAULTS TRUE SINCE README §145, AND USED TO DEFAULT FALSE.** There
    #: are no couriers any more — `settings.delivery_providers_enabled` is empty
    #: — so False is no longer "use a third party", it is "use nobody": such a
    #: restaurant matches neither `OrderService._queue_delivery` nor
    #: `self_delivery.runs.offer`, and its orders are cooked with no rider
    #: assigned and no row written to show it. The API now refuses to set it
    #: false for that reason; see `app/api/courier.py:set_mode`.
    #:
    #: `app/models/wallet.py` still describes the old default in its docstring
    #: as the reason wallets are created lazily. That history is accurate.
    self_delivery: Mapped[bool] = mapped_column(
        Boolean, default=True, server_default=text("true")
    )

    #: What the restaurant charges PER KILOMETRE for its own rider. Integer
    #: paise, README §5.
    #:
    #: ⚠️ A RATE, NOT A BILL (README §146). What a diner pays is this times the
    #: straight-line distance from the kitchen to their door, computed in the
    #: one place every total is computed — `app/delivery/pricing.py:
    #: self_delivery_fee_paise`, called from `CartService.calculate_totals`.
    #: Nothing multiplies it anywhere else.
    #:
    #: ⚠️ WHICH MEANS THE FEE IS UNKNOWABLE UNTIL AN ADDRESS IS. A cart with no
    #: address has no distance and therefore no delivery line — it shows the
    #: RATE instead, and every screen that names a total before the address is
    #: known marks it an estimate. That is the one behavioural difference
    #: between this and the flat fee it replaced.
    #:
    #: ⚠️ NULL MEANS "NEVER CONFIGURED", AND IS NOT THE SAME AS ZERO. Zero is a
    #: real, deliberate choice — free delivery — and a restaurant that picked it
    #: must not be re-asked every time somebody opens the page. Nullable is what
    #: lets the console prompt for a decision rather than defaulting a money
    #: value on the restaurant's behalf.
    #:
    #: ⚠️ CAPPED AT `SELF_DELIVERY_PER_KM_CAP_PAISE`. Not a courier's price —
    #: the restaurant is not paying an aggregator — so it is bounded on purpose,
    #: and the bound is enforced at the API rather than trusted to the console.
    self_delivery_per_km_paise: Mapped[int | None] = mapped_column(BigInteger)

    # Exact, not float: this multiplies money.
    #
    # ⚠️ DEFAULTS TO `GST_RATE`, NOT TO ZERO. See the constant: onboarding
    # stopped asking, so the default is now the answer rather than a placeholder
    # for one. Existing rows are untouched — a column default applies to new
    # inserts only, which is the intended blast radius.
    tax_rate: Mapped[float] = mapped_column(Numeric(5, 4), default=GST_RATE)

    #: Whether the prices on this restaurant's menu ALREADY contain the GST.
    #:
    #: ⚠️ **IT CHANGES WHERE THE TAX COMES FROM, NEVER WHETHER THERE IS ANY.**
    #: False adds `tax_rate` on top of the menu price; True says the menu price
    #: already contains it and the tax is EXTRACTED from what is there:
    #:
    #:     exclusive   tax = subtotal × rate
    #:     inclusive   tax = subtotal − subtotal ÷ (1 + rate)
    #:
    #: ⚠️ SETTING `tax_paise` TO ZERO FOR AN INCLUSIVE MENU WOULD BE THE OBVIOUS
    #: IMPLEMENTATION AND A FILING ERROR. `app/invoicing/service.py` builds a
    #: real tax invoice from `orders.tax_paise`, splits it into CGST and SGST
    #: and prints it under the restaurant's own GSTIN — so a zero there is a
    #: document understating the tax collected, in the restaurant's name.
    #:
    #: ⚠️ DEFAULTS FALSE, WHICH IS WHAT EVERY EXISTING ROW ALREADY DOES. Today
    #: every restaurant has tax added on top; a default of True would silently
    #: reduce the price of every order on the platform.
    prices_include_gst: Mapped[bool] = mapped_column(Boolean, default=False)

    #: WHO PAYS NOKVO'S PER-ORDER PLATFORM FEE — the diner, or this restaurant.
    #:
    #: False (the default, and what every existing row does): the fee is added
    #: to the diner's total and shown to them as its own line. The pricing sheet
    #: promises exactly that — "menu price + delivery charge + the platform fee
    #: per order" — and `app/cart/service.py` has charged it since §19.
    #:
    #: True: the fee is NOT added to the diner's total and is NEVER SHOWN TO
    #: THEM. NOKVO is still paid it — out of the restaurant's share, which is
    #: `total_paise − service_paise` and therefore shrinks by the fee on its
    #: own. See `app/cart/service.py:CartTotals` for why that arithmetic needed
    #: no change at all.
    #:
    #: ⚠️ **ONE ANSWER FOR THE WHOLE KITCHEN, ACROSS BOTH FULFILMENT MODES.**
    #: §187 made the fee itself depend on the mode — ₹7.50 delivered, ₹5
    #: collected — and this flag deliberately did not follow it. Who pays is a
    #: commercial stance a restaurant takes towards its diners; a kitchen that
    #: bears it on collections and passes it on deliveries would be quoting two
    #: different bills for the same food, and the console would have to explain
    #: a matrix instead of a choice.
    #:
    #: ⚠️ **NOT A DISCOUNT, AND NOT A WAIVER.** The fee is charged either way;
    #: this chooses whose pocket it comes from. A kitchen that switches this on
    #: is buying a round number on the diner's bill, and paying that order's fee
    #: for it.
    #:
    #: ⚠️ **DEFAULTS FALSE, AND A DEFAULT OF TRUE WOULD BE A PRICE CUT NOBODY
    #: AGREED TO.** Every restaurant on the platform today passes the fee on.
    #: Flipping the default would silently move the fee on every order from
    #: every diner's bill onto every restaurant's invoice — the same reasoning
    #: `prices_include_gst` states directly above.
    fee_borne_by_restaurant: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=text("false"), nullable=False
    )
    #: WHETHER THIS RESTAURANT TAKES DINE-IN ORDERS (§190).
    #:
    #: ⚠️ **NOT A FOURTH VALUE OF `fulfilment_modes`, AND THE DISTINCTION IS THE
    #: ONE THAT ENUM'S DOCSTRING DRAWS.** That column is the restaurant's OFFER
    #: — "what a diner may be given the choice of" — and `asks()` is true only
    #: for `both`. Dine-in is never offered as a choice: the table answers the
    #: question by being scanned. Adding it there would force `asks()` to
    #: express a combinatorial offer it was built not to express.
    #:
    #: ⚠️ **AND A COLUMN RATHER THAN AN `ordering_*` SETTING.** Those are scoped
    #: by `ordering_pilot_restaurant_ids`, whose own comment warns that leaving
    #: the list empty "ships that feature to every tenant at once". A column
    #: defaults false per row and has no such footgun — and dine-in is a thing a
    #: restaurant HAS (tables, with stickers on them), not a rollout cohort.
    #:
    #: ⚠️ **DEFAULTS TRUE SINCE §227, AND DEFAULTING FALSE MADE IT UNREACHABLE.**
    #: §196 wrote that "a capability column with no mechanism to set it is a
    #: feature that cannot be turned on", and built `app/dine_in/enable.py` to
    #: set it. That command is a terminal command behind a GitHub workflow —
    #: nothing in onboarding writes this, the console has no field for it, and
    #: there is no API that PATCHes it. So the mechanism exists and an ENGINEER
    #: is it: every restaurant onboarded arrived with dine-in off and stayed
    #: that way until somebody remembered. §196's own sentence, one level up.
    #:
    #: Every restaurant gets every feature, so the default is yes. What a
    #: restaurant that does not do table service has is no tables — and
    #: `_seat_from_scan` already requires an ACTIVE TABLE ROW matching the
    #: scanned code for this restaurant, so a kitchen with none is inert
    #: whatever this says. The column stays because the console reads it
    #: (`api/pricing.py` keys the dine-in fee copy on it) and because turning
    #: table service OFF for a kitchen that has tables is a real thing to want;
    #: it is no longer the thing standing between a new tenant and the feature.
    #:
    #: ⚠️ THE MIGRATION ALSO BACKFILLS EXISTING ROWS, because a column whose
    #: default changed describes new rows only — and "all restaurants" has to
    #: mean the ones already here.
    dine_in_enabled: Mapped[bool] = mapped_column(
        Boolean, default=True, server_default=text("true"), nullable=False
    )

    #: Whether this kitchen runs a TAB — one bill settled by staff when the
    #: table leaves — or charges for each round as it is sent.
    #:
    #: ⚠️ **A COLUMN SINCE §230, AND IT WAS A DEPLOYMENT-WIDE BOOLEAN (§205).**
    #: That is the wrong shape for what it decides. It is a COMMERCIAL TERM: it
    #: changes what a diner is told after every round, whether the round
    #: confirmation and "Order more" button (§209) are reachable at all, and
    #: whether an order is born `new` or `pending_payment`. A kitchen that wants
    #: money per round and one that runs a tab cannot both be right about a
    #: single `DINE_IN_RUNNING_TAB`, and with two tenants one of them is wrong
    #: about how it gets paid.
    #:
    #: Defaults TRUE, which is both the modern behaviour §205 built and the
    #: value production was already running. The migration backfills, so no
    #: existing kitchen changes how it charges.
    dine_in_running_tab: Mapped[bool] = mapped_column(
        Boolean, default=True, server_default=text("true"), nullable=False
    )

    prep_time_minutes: Mapped[int] = mapped_column(Integer, default=30)

    # ------------------------------------------------------ operating rules
    #
    # `hours` above stays exactly as it is: a human-readable string the composer
    # shows a diner ("11:00 - 23:00"). These are the machine-readable version,
    # added because nothing could READ that string — an order at 3am was
    # accepted without complaint.
    #
    # Nullable on purpose. A restaurant that has not configured hours is treated
    # as always open, which is the behaviour every existing row has today; this
    # must not retroactively close anyone.
    opens_at: Mapped[time | None] = mapped_column(Time)
    closes_at: Mapped[time | None] = mapped_column(Time)
    # IANA name. Stored per restaurant rather than assumed, because "is it open"
    # is a question about local time and the server's clock is not evidence.
    timezone: Mapped[str] = mapped_column(String(48), default="Asia/Kolkata")

    # Which language this kitchen's diners speak into a voice note: `"te"` or
    # `"multi"`, or NULL to follow `DEEPGRAM_LANGUAGE`.
    #
    # ⚠️ THE FIRST TRANSCRIPTION ATTEMPT, NOT THE ONLY ONE. No single Deepgram
    # request understands both Telugu and Hindi — `multi` carries Hindi and not
    # Telugu, `te` carries Telugu and nothing else, and language detection does
    # not list Telugu at all. `app/chat/voice.py` retries with the other setting
    # when the first comes back under confidence, so both work regardless of
    # what is stored here. What this buys is that the COMMON case for this
    # kitchen costs one billable request rather than two.
    #
    # ⚠️ NULL IS A REAL VALUE, NOT AN UNSET ONE. A restaurant that has never
    # thought about this should follow the deployment default and move when it
    # moves; writing `multi` here on its behalf pins it to today's answer.
    voice_language: Mapped[str | None] = mapped_column(String(8))

    # The manual switch, for a kitchen that is open but cannot take more —
    # a fryer down, a wedding order in. Independent of hours on purpose:
    # "closed now" and "not taking orders" are different sentences to a diner.
    accepts_orders: Mapped[bool] = mapped_column(Boolean, default=True)

    # Live orders (awaiting acceptance or being cooked) allowed at once.
    # 0 means no limit, which is what every existing restaurant gets.
    max_concurrent_orders: Mapped[int] = mapped_column(Integer, default=0)

    # How long the restaurant has to accept before the order is auto-cancelled.
    # PER RESTAURANT, not a global constant: this timer destroys real orders, so
    # a slow kitchen must be able to raise it rather than being told what its
    # own service level is. Generous by default.
    acceptance_sla_minutes: Mapped[int] = mapped_column(Integer, default=20)

    # ------------------------------------------------------ discovery
    #
    # Everything below serves the central discovery surface, not the console.
    # A restaurant that never appears in discovery is unaffected by all of it.

    # Coordinates for "near me". `delivery_area` above stays as it is: a
    # human-readable sentence a diner reads ("Within 6 km of Banjara Hills").
    # These are the machine-readable version, added for the same reason
    # `opens_at`/`closes_at` were — nothing could READ that string, so distance
    # could not be computed and "near me" could only ever be answered with a
    # guess.
    #
    # Nullable on purpose, and discovery must stay correct when they are NULL:
    # a restaurant without coordinates is ranked by the other signals and never
    # described as near or far. Inventing a distance is worse than omitting one.
    latitude: Mapped[float | None] = mapped_column(Float)
    longitude: Mapped[float | None] = mapped_column(Float)

    #: Which ways this kitchen will hand food over.
    #:
    #: ⚠️ **DEFAULTS TO `both` SINCE README §179, REVERSING §169.** A new
    #: kitchen is asked "delivery or takeaway?" from its first diner, and one
    #: that does not do collection is set to `delivery_only` during onboarding.
    #:
    #: §169 defaulted this to `delivery_only` and gave a reason that was right
    #: at the time and is worth keeping, because it still governs EXISTING
    #: rows: *"A default of `both` would silently start asking every diner on
    #: the platform a question their restaurant never agreed to answer."*
    #:
    #: ⚠️ **THAT ARGUMENT IS ABOUT ROWS THAT ALREADY EXIST, AND THIS CHANGE
    #: DOES NOT TOUCH ONE.** `a1c7f4e93b26` alters the column DEFAULT and runs
    #: no UPDATE; a default applies to an INSERT that omits the column and to
    #: nothing else. Every kitchen already on the platform keeps whatever it
    #: has. What changes is where the burden falls for the NEXT one: opt out of
    #: collection rather than opt in.
    #:
    #: ⚠️ **AND THE ONBOARDING WIZARD DOES NOT SEND THIS FIELD** —
    #: `app/schemas/admin.py:RestaurantCreate` has no `fulfilment_modes` — so
    #: the default is not one input among several, it is the whole answer for
    #: every kitchen created through the console. The day that field is added,
    #: the rep answers and this stops deciding.
    #:
    #: ⚠️ **AND IT COULD NOT HANG OFF THE TWO SWITCHES THAT ALREADY EXIST.**
    #: `self_delivery` means "carries its own food" and `app/api/courier.py:
    #: set_mode` refuses to set it false; `accepts_orders` shuts the whole shop.
    #: Neither can express "we do not deliver, but we are open".
    #:
    #: It is what decides whether the diner is ASKED. `both` asks; the other two
    #: set the mode and say nothing, because a question with one possible answer
    #: is a screen nobody should have to tap through.
    fulfilment_modes: Mapped["FulfilmentModes"] = mapped_column(
        Enum(FulfilmentModes, name="fulfilment_modes", native_enum=False),
        default=FulfilmentModes.both,
        server_default=text("'both'"),
    )

    #: How far this kitchen will deliver, in kilometres.
    #:
    #: NULL MEANS NO CHECK, and that is the whole compatibility story: every
    #: restaurant already on the platform keeps taking orders from everywhere,
    #: exactly as it did, until somebody sets a number. A zero or negative value
    #: is read the same way rather than as "deliver nowhere" — a restaurant that
    #: wants to stop delivering turns off `accepts_orders`, which is the control
    #: that actually says so.
    #:
    #: Checked against the ADDRESS's coordinates, which exist only once Google
    #: has resolved it (`app/chat/places.py`). An address nobody geocoded skips
    #: the check — see `app/chat/address.py:too_far` on why a missing input must
    #: never become a refusal.
    delivery_radius_km: Mapped[float | None] = mapped_column(Float)

    # ---------------------------------------------------- where couriers collect
    #
    # The kitchen's own address, in the parts a courier's create-order insists
    # on. Written from the SAME place picker that already sets the coordinates
    # above — it returns all of these and the console was discarding them, so a
    # restaurant that had told us where it is still had to type its city,
    # state and pincode again to connect Pidge. See README §113.
    #
    # ⚠️ NOT `registered_address`. That is the address on the GST registration,
    # which is a legal fact about the business and is frequently an accountant's
    # office rather than a kitchen. A rider sent there finds no food. Two
    # different addresses that are usually different; two columns.
    #
    # Nullable, like the coordinates, and for the same reason: a restaurant
    # that has not set one keeps working exactly as it did.
    pickup_address: Mapped[str | None] = mapped_column(String(400))
    city: Mapped[str | None] = mapped_column(String(80))
    state: Mapped[str | None] = mapped_column(String(80))
    #: The pincode. Named `postal_code` because `state_code` above is the GST
    #: state code and a `pincode`/`state_code` pair reads as one scheme.
    postal_code: Mapped[str | None] = mapped_column(String(12))

    # -------------------------------------------------------- GST identity
    #
    # ⚠️ THESE FIVE DECIDE WHETHER A TAX INVOICE MAY BE ISSUED AT ALL. Rule 46
    # of the CGST Rules requires the supplier's name, address and GSTIN on every
    # tax invoice, so a restaurant missing any of them gets an order receipt
    # instead — see `app/invoicing/service.py`. Nullable, because every
    # restaurant already on the platform has none and must keep taking orders.

    #: 15 characters, validated on shape AND checksum (`app/invoicing/gstin.py`).
    #: Its absence is what makes a supply un-invoiceable, so it is the single
    #: field the issuing path tests.
    gstin: Mapped[str | None] = mapped_column(String(15))

    #: The business's PAN. ⚠️ COMPULSORY AT ONBOARDING, NULLABLE IN THE COLUMN,
    #: and the two are not in conflict: every restaurant onboarded before KYC
    #: existed has none, and a NOT NULL here would have meant inventing one for
    #: them. The requirement lives at the gate that creates a restaurant, where
    #: it can be stated to a human who can go and fetch the document.
    business_pan: Mapped[str | None] = mapped_column(String(10))

    #: Whether the restaurant declares annual turnover above the GST
    #: registration threshold.
    #:
    #: ⚠️ A DECLARATION, NOT A MEASUREMENT, and it is stored as one. NOKVO
    #: cannot see a restaurant's books; what it can do is ask, record the
    #: answer, and refuse to onboard somebody who says "yes" without a GSTIN.
    #: The threshold is ₹20 lakh for a supply of services, which is what a
    #: kitchen selling prepared food is — and ₹10 lakh in the special category
    #: states, which is why the question is asked rather than computed from a
    #: number.
    #:
    #: Null on every restaurant onboarded before the question existed. It is
    #: required at CREATE and left alone on update, so a back catalogue is not
    #: made un-editable by a field nobody was asked for.
    turnover_above_threshold: Mapped[bool | None] = mapped_column(
        Boolean, nullable=True
    )

    #: The name on the registration, which is frequently NOT the trading name.
    #: "NOKVO AI LLP" and "Spice Route Kitchen" are the same business; only the
    #: first belongs on a tax invoice.
    legal_name: Mapped[str | None] = mapped_column(String(160))

    #: The address on the registration. `delivery_area` is a sentence a diner
    #: reads ("Within 6 km of Tolichowki") and is not this.
    registered_address: Mapped[str | None] = mapped_column(String(400))

    #: ⚠️ DERIVED FROM THE GSTIN'S FIRST TWO DIGITS, NEVER TYPED. It is the
    #: state code, and a stored copy that disagreed with the GSTIN would put a
    #: contradiction on a filed document. Stored rather than computed only so a
    #: query can group by it.
    state_code: Mapped[str | None] = mapped_column(String(2))

    #: The service accounting code for the supply. 996331 is "services provided
    #: by restaurants, cafes and similar eating facilities" and is right for
    #: essentially every kitchen here; a per-item `hsn_code` overrides it for
    #: the goods case. See `app/models/menu.py`.
    sac_code: Mapped[str] = mapped_column(String(8), default="996331")

    # ------------------------------------------------- where the money goes
    #
    # ⚠️ **THE FIRST COLUMNS IN THIS SYSTEM THAT POINT MONEY OUTWARD.** Every
    # other financial field above exists to COLLECT — the subscription, the
    # campaign, the service charge. These exist to settle a diner's payment to
    # the kitchen that cooked it, through Cashfree Easy Split.
    #
    # ⚠️ README §73.1 RECORDED NOKVO CUSTODY OF A RESTAURANT'S MONEY AS
    # CONSIDERED AND REJECTED, for the Pidge wallet, and §82 reaffirmed it.
    # Diner payments are decided the other way, deliberately — read the section
    # that says so before changing anything here.
    #
    # ⚠️ AND A TYPO IN THESE IS A STRANGER'S BANK ACCOUNT. `app/kyc/bank.py`
    # checks only shape, because neither field has a checksum; what actually
    # catches an error is Cashfree's penny-drop, which is why
    # `cashfree_vendor_id` existing is NOT the same as being settleable.
    bank_account_number: Mapped[str | None] = mapped_column(String(18))
    bank_ifsc: Mapped[str | None] = mapped_column(String(11))
    #: The name on the account. Often not `legal_name` and often not `name` —
    #: a proprietor's account is in their own name — so it is asked for rather
    #: than derived from either.
    bank_account_holder: Mapped[str | None] = mapped_column(String(120))

    #: Our id for this restaurant at Cashfree Easy Split.
    #:
    #: ⚠️ **PRESENT DOES NOT MEAN PAYABLE.** A freshly created vendor is
    #: `IN_BANK_VALIDATION` while Cashfree deposits a real rupee into the real
    #: account; it becomes `ACTIVE` later, or never. Checkout must ask
    #: `cashfree.vendor_ready` for the live status rather than reading this
    #: column and assuming — collecting a diner's money for an account that
    #: failed validation is discovered at settlement, which is far too late.
    cashfree_vendor_id: Mapped[str | None] = mapped_column(String(64))

    #: Who a PAYOUT is sent to, as Cashfree Payouts knows them.
    #:
    #: ⚠️ **NOT `cashfree_vendor_id`, AND SHARING ONE COLUMN IS THE TRAP.** That
    #: one is an Easy Split VENDOR — a different Cashfree product, a different
    #: API, a different object. A beneficiary is the destination of a transfer.
    #: An id minted by one product and handed to the other fails at the least
    #: useful possible moment: the transfer itself, with money in flight.
    #:
    #: Null until the restaurant's bank details have been registered with
    #: Payouts, which is what `payouts.service` does before its first transfer.
    cashfree_beneficiary_id: Mapped[str | None] = mapped_column(String(64))

    #: The photograph a kitchen is shown by on the marketplace.
    #:
    #: ⚠️ A SEPARATE FIELD FROM ANY DISH PHOTO, and not a convenience. The best
    #: picture of a restaurant is rarely a picture of one of its dishes — it is
    #: the room, the counter, the tandoor — and a card built from whichever dish
    #: happened to be photographed first shows a kitchen at its most arbitrary.
    #:
    #: Nullable, and the card is designed for null rather than degraded by it:
    #: `components/dine/market/Cover.tsx` falls back to the first available dish
    #: photo, then to a typographic cover keyed off the slug. A restaurant that
    #: never uploads anything still gets a card that looks made rather than
    #: broken. See README §64.
    cover_image_url: Mapped[str | None] = mapped_column(String(500))

    #: Up to five more pictures of the same kitchen — the room, the counter, the
    #: front, the people. Ordered: index 0 is shown first.
    #:
    #: ⚠️ SEPARATE FROM `cover_image_url` RATHER THAN THE FIRST ELEMENT OF THIS
    #: LIST, and that is a product decision, not a schema one. The cover is the
    #: one picture a kitchen is IDENTIFIED by — it is what a card renders and
    #: what a diner recognises in a rail of twelve — and folding it into a
    #: gallery makes it reorderable, which makes a restaurant's identity change
    #: because somebody dragged a photo. `Cover.tsx`'s three tiers read this
    #: column and nothing else.
    #:
    #: ⚠️ AND THE GALLERY IS NOT A FALLBACK FOR THE COVER. A kitchen with five
    #: gallery photos and no cover still gets tier two and then tier three,
    #: because a picture chosen to sit third in a gallery was not chosen to be
    #: the thing the kitchen is known by. See README §64 and §87.
    #:
    #: A JSON array rather than a `restaurant_photos` table, following `tags`
    #: below: a bounded, ordered list of scalars with no per-row metadata, read
    #: whole or not at all. A table would buy per-photo captions and independent
    #: deletion, and neither exists. Bounded in `schemas/admin.py` for the same
    #: reason `tags` is — the model should not be the only thing standing
    #: between a caller and an unbounded array.
    gallery_image_urls: Mapped[list[str]] = mapped_column(JSONColumn, default=list)

    # E.164 digits, no '+' — the form `wa.me/<number>` wants.
    #
    # Discovery hands a diner off to the restaurant's OWN WhatsApp to order, so
    # without this there is no destination and every handoff has to fall back to
    # one shared number with the slug written into the message. Nullable because
    # existing restaurants have none and must keep working.
    whatsapp_phone: Mapped[str | None] = mapped_column(String(20))

    # Seeded demo listings. Indexed so they can be excluded from a real
    # discovery result set with one predicate, and cleared with one DELETE once
    # real restaurants have onboarded — the same reason `Order.is_demo` exists.
    #
    # This flag is a correctness requirement, not bookkeeping: a demo listing
    # presented to a diner as a real business is a restaurant that cannot fill
    # the order.
    # The OWNER's personal number, not the shop's.
    #
    # `whatsapp_phone` above is the business line: discovery turns it into a
    # `wa.me` handoff, and anyone working the counter can read it. This is the
    # person who may eventually sign in and see the restaurant's revenue, so
    # the two must not be conflated even when a one-person shop uses the same
    # digits for both.
    #
    # Captured by the rep during onboarding, ahead of the login flow that will
    # use it, because the rep visits once. Chasing three hundred owners for a
    # phone number afterwards costs more than the column does.
    owner_phone: Mapped[str | None] = mapped_column(String(20))

    # ------------------------------------------------------ customer support
    #
    # Who the restaurant has put in charge of answering diners. One contact,
    # because that is what a kitchen actually has; a support TEAM is a table,
    # and this column migrates into one the way `delivery_partner_phone` would
    # have if it had ever been a column.
    #
    # ⚠️ THE EMAIL IS STORED AND NOT YET SENT TO. There is no mail vendor on
    # this deployment, so a ticket reaches the restaurant through the console
    # and nowhere else — which is a real gap, because a rep who never opens the
    # console never finds out, and the ranking penalty punishes exactly that.
    # Recorded here so the address is ready the day a sender exists, and so the
    # gap is visible rather than implied by an absent column.
    support_name: Mapped[str | None] = mapped_column(String(120))
    support_email: Mapped[str | None] = mapped_column(String(200))

    # What this kitchen calls itself, in its own words: "hyderabadi", "tiffin",
    # "late-night", "pure-veg".
    #
    # `cuisine` above is ONE string, and a restaurant is rarely one thing. A
    # place that does Hyderabadi biryani, morning tiffin and stays open past
    # midnight has three facts and one field to put them in — so two of them go
    # unsaid, and a diner searching for either never finds it.
    #
    # THESE ARE READ BY DISCOVERY, not decoration. `app/api/discovery.py`
    # matches a craving against name, cuisine and delivery area; tags widen
    # that surface with words the restaurant chose rather than words a form
    # offered. Same shape and same cast-to-String matching as `MenuItem.tags`,
    # which has done this job for dishes since README §29.
    #
    # Bounded in `schemas/admin.py` rather than here — an unbounded array on
    # this column is an unbounded `ilike` haystack on the diner's search path,
    # which is a performance problem wearing a product's clothes.
    tags: Mapped[list[str]] = mapped_column(JSONColumn, default=list)

    is_demo: Mapped[bool] = mapped_column(Boolean, default=False, index=True)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC)
    )

    categories: Mapped[list["MenuCategory"]] = relationship(  # noqa: F821
        back_populates="restaurant", cascade="all, delete-orphan"
    )
