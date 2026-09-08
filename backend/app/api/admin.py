"""The staff console — every restaurant, and the ability to create one.

THIS FILE DOES THE THING THE REST OF THE API FORBIDS. `app/api/whatsapp.py`
opens by saying it plainly: *"A restaurant id in a request body would let any
signed-in merchant connect, poll, or retire another restaurant's WhatsApp
number."* Every route here takes exactly that — `restaurant_id` from the path,
not from the session.

That is safe only because the authorising question is different. Elsewhere the
question is "which restaurant is this caller's?", answered by
`tenancy.RestaurantId` and unanswerable any other way. Here it is "may this
caller act across all of them?", answered by `admin.require_superadmin`, and
the restaurant is then an argument like any other.

The two must never blur, so they are kept apart by construction:

  * `require_superadmin` is declared ONCE, on the router, so a route added
    later inherits it and cannot forget it;
  * this module must never import `RestaurantId` or `current_restaurant_id`;
  * `tests/api/test_route_authz.py` walks the assembled app and fails the build
    if either rule is broken — including a route registered on the wrong
    router, which no amount of reading this file would catch.

A tenant route binds `rid: RestaurantId`. An admin route binds
`restaurant_id: int` from the path. Two names for two provenances, so a
reviewer can see which family a route belongs to without scrolling to the
decorator.

WHAT THIS FILE DELIBERATELY DOES NOT DO. It does not let staff read a
restaurant's orders, menu or analytics. `current_restaurant_id` is untouched,
and a superadmin hitting `/api/orders` still sees only their own restaurant —
or 409, since staff accounts should have no `restaurant_id` at all. If NOKVO
ever needs to see a tenant's orders that is an explicit route added
deliberately, with its own audit trail; never an implicit widening of a route a
merchant also uses.
"""

from __future__ import annotations

import logging
from typing import Annotated

from fastapi import (
    Body,
    APIRouter,
    BackgroundTasks,
    Depends,
    File,
    HTTPException,
    Query,
    UploadFile,
    status,
)
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.admin import SuperAdmin, require_superadmin
from app.core.audit import changed_fields, record
from app.core.money import rupees
from app.api.courier import connect_pidge
from app.api.wallet import _view as wallet_view
from app.schemas.courier import DeliverySettingsOut, PartnerConnectIn
from app.schemas.wallet import AdjustIn, WalletOut
from app.wallet import service as wallet_service
from app.wallet.service import wallet_for
from app.core.db import get_session
from app.identity.owner import SIGNS_IN, provision_owner
from app.menu import routes as imports
from app.core.storage import delete_blob
from app.models import (
    DeliveryPartner,
    Restaurant,
    RestaurantDocument,
    Subscription,
    SubscriptionStatus,
    User,
)
from app.models import plan as plan_catalog
from app.kyc import staging
from app.api import terms as terms_api
from app.models.restaurant import SELF_DELIVERY_FEE_CAP_PAISE
from app.models.order import Order, OrderStatus
from app.models.user import UserRole
from app.models.whatsapp import ConnectionStatus, WhatsAppAccount
from app.core.config import settings
from app.onboarding.service import OnboardingError, OnboardingService, PhoneNumberTaken
from app.schemas.admin import (
    OnboardIn,
    PartnerCreate,
    PartnerOut,
    PartnerUpdate,
    OnboardOut,
    OwnerAccountOut,
    RestaurantCreate,
    RestaurantDeleted,
    RestaurantDetail,
    RestaurantRow,
    RestaurantUpdate,
    SignupConfig,
    derive_slug,
    required_document_kinds,
)
from app.channels.meta import GRAPH_VERSION
from app.schemas.menu_json import MenuJSONResult
from app.schemas.menu_import import (
    BulkDecision,
    ImportItemUpdate,
    ImportOut,
    ImportRow,
    PublishOut,
)
from app.schemas.whatsapp import ConnectionOut, connection_out

# The guard is declared HERE, once, rather than on each route. A per-route
# `user: SuperAdmin` is opt-in, and the failure mode of forgetting it is a
# wide-open cross-tenant endpoint.
router = APIRouter(
    prefix="/api/admin",
    tags=["admin"],
    dependencies=[Depends(require_superadmin)],
)

log = logging.getLogger("nokvo.api.admin")

SessionDep = Annotated[AsyncSession, Depends(get_session)]


async def _restaurant(db: AsyncSession, restaurant_id: int) -> Restaurant:
    """Load it, or 404.

    404 here means "no such restaurant" and nothing else — the caller has
    already passed the staff gate, which answers with 403. Two questions, two
    answers; see `app/core/admin.py`.
    """
    found = await db.get(Restaurant, restaurant_id)
    if found is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No such restaurant")
    return found


@router.get("/restaurants", response_model=list[RestaurantRow])
async def list_restaurants(
    db: SessionDep,
    q: Annotated[str | None, Query(max_length=80)] = None,
    connection: Annotated[ConnectionStatus | None, Query()] = None,
    include_demo: Annotated[bool, Query()] = False,
    limit: Annotated[int, Query(ge=1, le=200)] = 100,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> list[RestaurantRow]:
    """Every restaurant, with its WhatsApp connection.

    ONE QUERY, with an outer join — not a per-row `OnboardingService.get()`.
    The join is the whole reason this reads well at three hundred restaurants
    and the N+1 version would not.

    `include_demo` defaults to False because `app/seed_discovery.py` marks its
    fixtures demo, and a staff console that opens on forty fake restaurants is
    a console nobody trusts.
    """
    query = (
        select(Restaurant, WhatsAppAccount)
        .outerjoin(WhatsAppAccount, WhatsAppAccount.restaurant_id == Restaurant.id)
        .order_by(Restaurant.name)
        .limit(limit)
        .offset(offset)
    )
    if not include_demo:
        query = query.where(Restaurant.is_demo.is_(False))
    if q:
        term = f"%{q.strip().lower()}%"
        query = query.where(Restaurant.name.ilike(term) | Restaurant.slug.ilike(term))
    if connection is not None:
        query = query.where(WhatsAppAccount.status == connection)

    rows = (await db.execute(query)).all()
    return [
        RestaurantRow(
            id=restaurant.id,
            slug=restaurant.slug,
            name=restaurant.name,
            cuisine=restaurant.cuisine,
            whatsapp_phone=restaurant.whatsapp_phone,
            accepts_orders=restaurant.accepts_orders,
            is_demo=restaurant.is_demo,
            created_at=restaurant.created_at,
            whatsapp=connection_out(account) if account is not None else None,
        )
        for restaurant, account in rows
    ]


# THERE IS NO PLAIN "CREATE RESTAURANT" ROUTE, DELIBERATELY.
#
# It existed until Embedded Signup landed, and it let a rep create a restaurant
# that had no WhatsApp connection — which is a restaurant that cannot take an
# order, occupying a slug and appearing in the list as though it were real.
#
# Creation now happens only through `POST /restaurants/onboard`, in the same
# call that links the WABA. See that route for why the ordering makes an
# abandoned popup leave nothing behind.

@router.get("/restaurants/{restaurant_id}", response_model=RestaurantDetail)
async def get_restaurant(restaurant_id: int, db: SessionDep) -> Restaurant:
    return await _restaurant(db, restaurant_id)


@router.patch("/restaurants/{restaurant_id}", response_model=RestaurantDetail)
async def update_restaurant(
    restaurant_id: int, body: RestaurantUpdate, db: SessionDep, actor: SuperAdmin
) -> Restaurant:
    """Edit anything except the slug and `is_demo` — see `schemas/admin.py`.

    Only fields the caller actually sent are applied. Without
    `exclude_unset` every absent field would arrive as None and blank the row,
    which is the difference between PATCH and PUT and is easy to get wrong.
    """
    restaurant = await _restaurant(db, restaurant_id)

    sent = {k: v for k, v in body.model_dump(exclude_unset=True).items()
            if v is not None}
    # Read BEFORE writing, and compare values rather than trusting the request
    # body — a PATCH that sets a field to what it already held is not a change,
    # and recording it as one makes the log noisier every time somebody saves a
    # form without editing it.
    before = {field: getattr(restaurant, field) for field in sent}

    for field, value in sent.items():
        setattr(restaurant, field, value)
    _derive_state_code(restaurant)

    # ⚠️ CHECKED ON THE RESULTING STATE, NOT ON THE REQUEST BODY. "Switch
    # self-delivery on" and "set the fee" can arrive in either order, in one
    # PATCH or two, and a rule written against `sent` would pass a request that
    # enables the switch while the column is still NULL — which is precisely
    # the "configure it the first time" case this exists to enforce.
    #
    # NULL is the unconfigured state; 0 is a real choice (free delivery) and is
    # accepted. See `Restaurant.self_delivery_fee_paise`.
    if restaurant.self_delivery and restaurant.self_delivery_fee_paise is None:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            "Set a delivery fee before switching on self-delivery. Send "
            "self_delivery_fee_paise as well — 0 for free delivery, up to "
            f"{SELF_DELIVERY_FEE_CAP_PAISE} paise.",
        )

    # ⚠️ SELF-DELIVERY IS REFUSED WHILE THE DELIVERY WALLET HOLDS ANYTHING.
    # Money already put in is committed to couriers: a kitchen spends it down
    # and is then free to go in-house. It also makes the empty wallet coherent
    # rather than a dead end — the balance reaches zero, couriers stop, and
    # switching to your own rider is precisely what you are now allowed to do.
    #
    # Checked on the RESULTING STATE for the same reason the fee rule above is:
    # "turn self-delivery on" and "spend the wallet down" arrive in either
    # order, in one PATCH or across two.
    #
    # ⚠️ NO WALLET MEANS NO RULE. A restaurant that was never put on the
    # prepaid model switches as freely as it did before the wallet existed —
    # `app/models/wallet.py` explains why absence is not a zero balance.
    # `sent`, not `restaurant`: the rule is about a request that TURNS the
    # switch on. A PATCH that only changes the fee on an already-self-
    # delivering restaurant must not be refused by it, and neither must a
    # re-send of `self_delivery: true` to a restaurant already there.
    if sent.get("self_delivery") and not before.get("self_delivery"):
        purse = await wallet_for(db, restaurant.id)
        if purse is not None and purse.balance_paise > 0:
            raise HTTPException(
                status.HTTP_400_BAD_REQUEST,
                "Spend your delivery wallet down before switching to your own "
                f"rider: {rupees(purse.balance_paise)} left. It is prepaid for "
                "NOKVO’s delivery partners and cannot be carried over.",
            )


    moved = changed_fields(before, sent)
    if moved:
        record(
            db,
            actor=actor,
            action="restaurant.updated",
            target_type="restaurant",
            target_id=restaurant.id,
            detail=moved,
        )

    await db.commit()
    await db.refresh(restaurant)
    return restaurant


# ------------------------------------------------------------ embedded signup
#
# THE ONLY WAY A RESTAURANT IS ONBOARDED. There is no merchant-facing connect
# route any more and no NOKVO-minted signup link: the owner completes Meta's
# popup on the rep's screen, and the code it returns is what creates both the
# restaurant and its WhatsApp connection.


def _fail(exc: OnboardingError) -> HTTPException:
    """Provider refusals, mapped the way `app/api/whatsapp.py` maps them.

    503 for permanent — a deployment or permission problem an operator has to
    fix. 502 for anything else — Meta had a moment, try again.

    The message is passed through VERBATIM, unlike the merchant console. Staff
    are the audience here: `resolve_waba` refuses by naming the exact missing
    permission, and on this screen that is the answer rather than a support
    ticket.
    """
    if isinstance(exc, PhoneNumberTaken):
        return HTTPException(status.HTTP_409_CONFLICT, str(exc))
    code = (
        status.HTTP_503_SERVICE_UNAVAILABLE
        if exc.permanent
        else status.HTTP_502_BAD_GATEWAY
    )
    return HTTPException(code, str(exc))


@router.get("/signup-config", response_model=SignupConfig)
async def signup_config() -> SignupConfig:
    return SignupConfig(
        app_id=settings.whatsapp_app_id,
        config_id=settings.whatsapp_signup_config_id,
        graph_version=GRAPH_VERSION,
        ready=bool(settings.whatsapp_app_id and settings.whatsapp_signup_config_id),
    )


@router.post(
    "/restaurants/onboard",
    response_model=OnboardOut,
    status_code=status.HTTP_201_CREATED,
)
async def onboard(body: OnboardIn, db: SessionDep, actor: SuperAdmin) -> OnboardOut:
    """Create a restaurant and link its WhatsApp, or create nothing at all.

    THE ORDER IS THE DESIGN. Meta is called BEFORE anything is written, so an
    abandoned popup or a refused grant leaves no half-restaurant behind. The
    token is then committed BEFORE the subscribe and register calls, so a
    failure after that point leaves a restaurant that can be finished with
    `retry` rather than a spent, single-use code and nothing to show for it.

    IT ALSO CREATES THE OWNER'S CONSOLE ACCOUNT, and this is the only place
    that can. Owners cannot sign up — they sign in with Facebook or not at all
    (README §40) — so the single moment NOKVO holds proof of who the owner is
    is the popup they just completed on the rep's laptop. `provision_owner`
    reports rather than raises: a restaurant whose owner account could not be
    made is still connected and still takes orders, and throwing away a working
    WABA and a spent code over it would be the worse outcome.
    """
    service = OnboardingService(db)

    # 0. THE CHEAP REFUSALS FIRST, BEFORE META IS CALLED AT ALL.
    #
    # ⚠️ ORDER MATTERS HERE FOR A REASON THAT COSTS REAL MONEY. Meta's `code` is
    # SINGLE-USE. Spending it and then discovering the rep forgot a PAN card
    # means the owner has to walk back through the Embedded Signup popup — so
    # everything answerable without a network call is answered first.
    plan = plan_catalog.get(body.plan_code)
    if plan is None:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY,
            f"{body.plan_code!r} is not a plan. Choose one of: "
            f"{', '.join(p.code for p in plan_catalog.PLANS)}.",
        )

    try:
        staged = [staging.read(handle) for handle in body.documents]
    except staging.BadHandle as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, str(exc)) from None

    present = {item["kind"] for item in staged}
    required = required_document_kinds(body.business_type)
    missing = [k for k in required if k not in present]
    if missing:
        # ⚠️ FAIL CLOSED. "Compulsory" that can be skipped is a field, not a
        # requirement — and the moment to insist is while the owner is standing
        # there with their phone, not in a chase-up a fortnight later.
        business = (
            "a sole proprietor"
            if body.business_type == "sole_proprietor"
            else "this business"
        )
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY,
            f"Upload the required document(s) for {business}: "
            + " and the ".join(k.value.replace("_", " ") for k in missing)
            + " before creating this restaurant.",
        )

    # ⚠️ THE SAME RULE `update_restaurant` ENFORCES, NOW THAT THIS ROUTE CAN
    # REACH IT. `self_delivery` was not settable at creation until the onboarding
    # wizard started asking the delivery question, so a restaurant could only
    # ever arrive at the switch through a PATCH — where the check already lives.
    # It can now arrive here, and a row created with the switch on and the fee
    # NULL is exactly the state that rule exists to prevent: nullable means
    # "never configured", so nothing would ever re-ask, and the kitchen would
    # deliver for an amount nobody agreed.
    #
    # Among the cheap refusals, before Meta is called, for this route's stated
    # reason — the code is single-use, and spending it on a request that was
    # answerable without a network call costs the owner another trip through the
    # popup.
    if (
        body.restaurant.self_delivery
        and body.restaurant.self_delivery_fee_paise is None
    ):
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY,
            "Set a delivery fee before switching on self-delivery. Send "
            "self_delivery_fee_paise as well — 0 for free delivery, up to "
            f"{SELF_DELIVERY_FEE_CAP_PAISE} paise.",
        )

    # 1-3. No database. Nothing exists yet if this refuses.
    try:
        grant = await service.exchange(
            body.code,
            waba_hint=body.waba_id,
            phone_hint=body.phone_number_id,
        )
    except OnboardingError as exc:
        raise _fail(exc) from None

    # 4. The restaurant and its connection, one transaction.
    fields = body.restaurant.model_dump(exclude_unset=True, exclude={"name", "slug"})
    restaurant = Restaurant(
        name=body.restaurant.name,
        slug=body.restaurant.slug or derive_slug(body.restaurant.name),
        business_type=body.business_type,
        **{k: v for k, v in fields.items() if v is not None},
    )
    _derive_state_code(restaurant)
    # ⚠️ CREATED SHUT. The owner has not agreed to anything yet — the terms link
    # below goes to their phone and the restaurant starts serving only when they
    # use it. Creating it open would mean a kitchen taking money under an
    # agreement nobody had accepted, which is the thing the agreement is for.
    restaurant.accepts_orders = False
    db.add(restaurant)
    try:
        await db.flush()

        # The plan, unpaid and unmandated so far. `pending_mandate` is a normal
        # state: UPI Autopay is approved on the owner's phone, minutes or a day
        # from now, and blocking go-live on it would strand a working kitchen.
        db.add(
            Subscription(
                restaurant_id=restaurant.id,
                plan_code=plan.code,
                term_months=plan.months,
                status=SubscriptionStatus.pending_mandate,
            )
        )

        for item in staged:
            db.add(
                RestaurantDocument(
                    restaurant_id=restaurant.id,
                    kind=item["kind"],
                    blob_name=item["blob_name"],
                    content_type=item["content_type"],
                    size_bytes=item["size_bytes"],
                    uploaded_by_user_id=item["uploaded_by"],
                    # ⚠️ NOT VERIFIED. Nobody has looked at these yet, and the
                    # rep who uploaded them is not the check — see
                    # `app/models/document.py`.
                )
            )

        terms_token, _ = await terms_api.mint(
            db, restaurant, sent_by_user_id=actor.id
        )

        account = await service.attach(restaurant, grant, actor=f"admin:{actor.id}")
        outcome, owner = await provision_owner(
            db, restaurant, grant.owner_facebook_user_id
        )
        record(
            db,
            actor=actor,
            action="restaurant.onboarded",
            target_type="restaurant",
            target_id=restaurant.id,
            detail={
                "slug": restaurant.slug,
                "waba_id": grant.waba_id,
                # WHICH account, never the Facebook id behind it. The audit log
                # is read during incidents by people who need to know that an
                # owner account was made and which one — not to be handed a
                # durable identifier for a third party's Meta profile.
                "owner_account": outcome.value,
                "owner_user_id": owner.id if owner else None,
                "plan": plan.code,
                # Kinds, never blob names: the audit log is read during
                # incidents and should not be a directory of object keys.
                "documents": sorted(k.value for k in present),
            },
        )
        await db.commit()
    except PhoneNumberTaken as exc:
        await db.rollback()
        await _discard_staged(staged)
        raise _fail(exc) from None
    except IntegrityError:
        await db.rollback()
        await _discard_staged(staged)
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            f"A restaurant already uses the slug "
            f"{body.restaurant.slug or derive_slug(body.restaurant.name)!r}.",
        ) from None
    except OnboardingError as exc:
        await db.rollback()
        await _discard_staged(staged)
        raise _fail(exc) from None

    # 5-8. The grant is durable now; a failure here is recoverable via retry.
    try:
        await service.activate(account, actor=f"admin:{actor.id}")
    except OnboardingError as exc:
        log.warning(
            "restaurant %s onboarded but not activated: %s", restaurant.id, exc
        )

    await db.refresh(restaurant)
    await db.refresh(account)
    if owner is not None:
        await db.refresh(owner)
    return OnboardOut(
        restaurant=RestaurantDetail.model_validate(restaurant),
        whatsapp=connection_out(account),
        owner=OwnerAccountOut(
            outcome=outcome.value,
            can_sign_in=outcome in SIGNS_IN,
            # Named only when the owner can actually use it. Reading out the
            # name of a staff account, or of the account that runs somebody
            # else's restaurant, would be worse than saying nothing.
            name=owner.name if (owner is not None and outcome in SIGNS_IN) else None,
        ),
        terms_url=terms_api.link_for(terms_token) if terms_token else None,
        plan_code=plan.code,
    )


async def _discard_staged(staged: list[dict]) -> None:
    """Remove documents uploaded for a restaurant that was never created.

    ⚠️ THE ROLLBACK UNDOES THE ROWS, NOT THE OBJECTS. The files went to Spaces
    before the transaction opened — they had to, because a handle cannot name an
    object that does not exist yet — so a failed create would otherwise leave
    business PAN cards in the bucket with nothing referencing them. Best-effort
    and loud: an object that survives is listed by name in the log, because the
    only thing worse than an orphaned identity document is an orphaned identity
    document nobody knows about.
    """
    for item in staged:
        try:
            await delete_blob(item["blob_name"])
        except Exception:  # noqa: BLE001 — the create already failed
            log.exception(
                "KYC OBJECT LEFT IN THE BUCKET after a failed onboarding: %s. "
                "Remove it by hand.",
                item["blob_name"],
            )


#: Tables the database erases along with a restaurant, and the column that
#: carries them. NOT a hand-kept list of what to delete — the cascade does that,
#: and doing it here in Python would be a second, drifting definition of the
#: schema. This exists only to COUNT what is about to be lost, so the audit row
#: and the response can say what the cascade took.
#:
#: ⚠️ Verified against the live database, not inferred from the models:
#: `SELECT ... FROM information_schema.referential_constraints WHERE
#: delete_rule = 'CASCADE'` on the `restaurants` referent.
_CASCADES: tuple[str, ...] = (
    "orders", "carts", "menu_items", "menu_categories", "menu_option_groups",
    "menu_options", "menu_item_taste_edges", "menu_imports", "menu_import_items",
    "catalog_products", "whatsapp_accounts", "courier_accounts", "courier_stats",
    "deliveries", "diner_addresses", "diner_sessions", "login_codes",
    # The restaurant's own riders and their trips.
    #
    # `delivery_pings` is deliberately absent, and not for `_UNCOUNTED_CASCADE`'s
    # reason: it has no link to `restaurants` at all. It cascades off
    # `delivery_runs`, one level further down, exactly as `order_items` cascades
    # off `orders` — and neither is counted here. This tuple is "tables that
    # hang off a restaurant directly", which is what `_tally` can query.
    "delivery_partners", "delivery_runs", "order_feedback",
    # The prepaid delivery wallet, its ledger and its top-up intents. All three
    # carry `restaurant_id`, so `_tally` counts them directly.
    #
    # ⚠️ DELETING A RESTAURANT DESTROYS ITS LEDGER. That is the correct cascade
    # — the rows are meaningless without the restaurant — but it is also money,
    # so the count is what the response and the audit row report, and
    # `admin_audit_log` deliberately has no foreign key to `restaurants` so it
    # survives to say the wallet existed at all.
    "delivery_wallets", "delivery_wallet_entries", "wallet_topups",
    # A diner's complaints about this restaurant. They go with it: a ticket
    # about a kitchen that no longer exists describes nothing.
    "support_tickets",
    # ⚠️ DELETING A RESTAURANT DESTROYS ITS ISSUED TAX INVOICES, and that is
    # worth reading twice before anyone presses the button. They are the only
    # rows here that a tax authority may later ask for, and the series they
    # belong to cannot be reconstructed from anything that survives. The
    # cascade is still right — an invoice is a document ABOUT a supplier, and
    # keeping orphans that name a business no longer on the platform would be
    # worse — but the count is what the response and the audit row report, and
    # `admin_audit_log` carries no FK to `restaurants` precisely so it survives
    # to say the documents existed.
    #
    # `invoice_lines` is deliberately absent, for `delivery_pings`' reason
    # above: it has no link to `restaurants` at all and cascades off
    # `invoices`, one level further down.
    "invoices",
    # The commercial relationship: the plan they bought, the documents proving
    # who they are, and the agreement they accepted.
    #
    # ⚠️ THE DOCUMENT ROWS CASCADE BUT THE FILES DO NOT. `restaurant_documents`
    # holds a `blob_name`, not the bytes, so the database forgetting the row
    # leaves a business PAN sitting in the bucket that NOTHING references any
    # more — personal data with no record of whose it was and no route to
    # deleting it. `_document_blobs` below collects the keys before the cascade
    # and the route removes them after it, which is the only moment both the
    # rows and the reason to delete them still exist.
    "subscriptions", "restaurant_documents", "terms_acceptances",
)

#: ⚠️ `diner_taste_edges` CASCADES TOO AND IS DELIBERATELY ABSENT ABOVE. Its
#: column is `source_restaurant_id`, not `restaurant_id`, so `_tally` — which
#: filters every table by the same column name — would raise `UndefinedColumn`
#: on it. The rows are still removed by the database; they are simply not
#: counted. Named here so the omission reads as a decision rather than the gap
#: it looks like, and so nobody "fixes" it by adding the table.
_UNCOUNTED_CASCADE = ("diner_taste_edges",)

def _derive_state_code(restaurant: Restaurant) -> None:
    """Keep `state_code` equal to the GSTIN's first two digits.

    ⚠️ DERIVED, NEVER TYPED. A stored copy that disagreed with the GSTIN would
    put a contradiction on a filed tax document — see
    `app/models/restaurant.py:state_code`. Called on every path that can write
    a GSTIN, so the two cannot drift apart.
    """
    restaurant.state_code = restaurant.gstin[:2] if restaurant.gstin else None


#: Tables whose rows SURVIVE with `restaurant_id` set to NULL. A different fact
#: from the above and reported separately: "orphaned" is not "deleted", and a
#: response that merged them would overstate what the operation destroyed.
#:
#: ⚠️ `users` IS `SET NULL` TOO AND IS DELIBERATELY ABSENT. This route deletes
#: the restaurant's owners outright and reports them under `deleted`, so
#: counting them here as well would have one account appear in both columns —
#: destroyed and survived — which is worse than not reporting it. The only user
#: this route genuinely orphans is a superadmin carrying a `restaurant_id`, and
#: that is the case `test_a_superadmin_is_never_deleted` pins.
_ORPHANS: tuple[str, ...] = (
    "notifications", "outbox_events", "processed_messages",
    "preference_signals", "whatsapp_account_events",
    # ⚠️ COST HISTORY OUTLIVES THE RESTAURANT, ON PURPOSE. A month's model
    # spend is a fact about what NOKVO paid, not about a tenant, and cascading
    # it would let deleting a restaurant quietly rewrite last month's bill.
    # `llm_calls` holds no message content and no diner identity, so there is
    # nothing in it that a departing restaurant has a claim to erase.
    "llm_calls",
    # ⚠️ SAME ARGUMENT AS `llm_calls`, AND FOR THE SAME MONTH'S BILL. A
    # restaurant leaving does not un-send the marketing and utility messages
    # Meta already charged us for, and cascading them would let a delete
    # quietly rewrite a WhatsApp invoice. It holds no message CONTENT — a
    # category, a recipient's number and a price band — see
    # `app/models/message_usage.py`.
    "whatsapp_message_usage",
)


async def _tally(db: AsyncSession, tables: tuple[str, ...], restaurant_id: int) -> dict[str, int]:
    """Count rows per table for one restaurant, skipping the empty ones.

    Table names come from the module-level tuples above and never from a
    request, so the interpolation below cannot be reached by a caller — but the
    id is still bound as a parameter rather than formatted in.
    """
    from sqlalchemy import text

    counts: dict[str, int] = {}
    for table in tables:
        total = (
            await db.execute(
                text(f"SELECT count(*) FROM {table} WHERE restaurant_id = :rid"),
                {"rid": restaurant_id},
            )
        ).scalar_one()
        if total:
            counts[table] = int(total)
    return counts


@router.delete("/restaurants/{restaurant_id}", response_model=RestaurantDeleted)
async def delete_restaurant(
    restaurant_id: int,
    db: SessionDep,
    actor: SuperAdmin,
    confirm: Annotated[
        str,
        Query(description="The restaurant's slug, typed back. Guards against a "
                          "mistyped id deleting the wrong tenant."),
    ],
    force: Annotated[
        bool,
        Query(description="Delete even with orders still in flight."),
    ] = False,
) -> RestaurantDeleted:
    """⚠️ HARD DELETE. The restaurant and everything cascading from it, gone.

    THERE IS NO UNDO AND NO SOFT-DELETE FALLBACK. Sixteen tables cascade,
    `orders` among them — which means this destroys the revenue history that
    `COUNTED` (`app/models/order.py:72`) derives analytics from. A deleted
    restaurant does not become a zero in last month's numbers; it removes the
    rows those numbers were computed from. That is what "completely" means and
    it is the whole reason for the two guards below.

    ⚠️ **`confirm` MUST BE THE SLUG**, not the id. The id is already in the
    path, so confirming with it would only prove the caller can copy a number
    they may have typed wrong in the first place — which is the exact mistake
    worth catching. Naming the tenant is a second, independent statement of
    intent, the idiom every "type the repository name" dialog uses.

    ⚠️ **ORDERS IN FLIGHT REFUSE**, unless `force`. Deleting mid-service throws
    away food somebody is waiting for and a diner who will never hear again —
    `app/orders/sla.py:39-41` refuses to touch orders mid-cook for the same
    reason, "because only a human can decide what happened to real food". Here
    a human can decide, so this is a 409 they may override rather than a
    prohibition.

    WHAT IS NOT CLEANED UP, AND CANNOT BE. `whatsapp_accounts` cascades away,
    which discards the Meta identifiers — but Meta's own side is untouched: the
    WABA still has our app installed, because `OnboardingService.disconnect` is
    a local status change and there is no API call that undoes an install.
    Retire the connection through `DELETE /restaurants/{id}/whatsapp` FIRST if
    that matters; afterwards there is nothing left to retire it with.

    Owner accounts are deleted with the restaurant. `users.restaurant_id` is
    `ON DELETE SET NULL`, so left alone they would become accounts that can
    sign in and belong to nothing. ⚠️ A superadmin is never deleted, whatever
    their `restaurant_id` says — staff outlive tenants.
    """
    restaurant = await _restaurant(db, restaurant_id)

    if confirm != restaurant.slug:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            f"Confirmation does not match. To delete restaurant {restaurant_id}, "
            f"pass confirm={restaurant.slug!r}.",
        )

    live = (
        await db.execute(
            select(func.count())
            .select_from(Order)
            .where(
                Order.restaurant_id == restaurant_id,
                Order.status.notin_((OrderStatus.completed, OrderStatus.cancelled)),
            )
        )
    ).scalar_one()
    if live and not force:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            # ⚠️ WORDED FOR BOTH READERS. This string is shown verbatim in the
            # console, where "repeat with force=true" is nonsense next to a
            # button — and it is also all an API caller gets, so it still has
            # to name the way out. "Delete anyway" is the button's own label.
            f"{restaurant.slug} has {live} order(s) still in flight. Settle "
            f"them first, or delete anyway to override.",
        )

    # COUNTED BEFORE THE DELETE, because afterwards there is nothing to count.
    deleted = await _tally(db, _CASCADES, restaurant_id)
    orphaned = await _tally(db, _ORPHANS, restaurant_id)

    # ⚠️ AND THE KYC OBJECT KEYS, FOR THE SAME REASON — AFTERWARDS THERE IS
    # NOTHING TO READ THEM FROM. The cascade removes the rows that name these
    # files; the files themselves live in Spaces and would survive forever,
    # unreferenced. An orphaned menu photograph is litter. An orphaned business
    # PAN is somebody's identity document that nobody can find to delete.
    blobs = (
        (
            await db.execute(
                select(RestaurantDocument.blob_name).where(
                    RestaurantDocument.restaurant_id == restaurant_id
                )
            )
        )
        .scalars()
        .all()
    )

    # Owners go with the restaurant; staff never do.
    #
    # ⚠️ SELECTED BY WHAT AN OWNER IS, NOT BY WHAT ONE STAFF ROLE IS NOT. This
    # read `role != superadmin`, which was correct while `superadmin` was the
    # only staff tier and became a way to delete an ultraadmin the moment a
    # second one existed — deleting a restaurant would have taken the platform's
    # highest-privilege account with it if that account were ever attached to
    # one. Naming the role that is actually meant cannot rot as tiers are added.
    owners = (
        await db.execute(
            select(User).where(
                User.restaurant_id == restaurant_id,
                User.role == UserRole.owner,
            )
        )
    ).scalars().all()
    for owner in owners:
        await db.delete(owner)
    if owners:
        deleted["users"] = len(owners)

    # ⚠️ THE AUDIT ROW IS WRITTEN BEFORE THE DELETE AND IN THE SAME
    # TRANSACTION. `admin_audit_log` has no foreign key to `restaurants` —
    # checked, not assumed — so it survives the cascade and becomes the only
    # remaining evidence that this tenant existed. Recording it afterwards in a
    # second transaction would let the delete commit and the record fail, which
    # is the exact split `app/core/audit.py:4-7` exists to prevent.
    record(
        db,
        actor=actor,
        action="restaurant.deleted",
        target_type="restaurant",
        target_id=restaurant_id,
        detail={
            "slug": restaurant.slug,
            "name": restaurant.name,
            "deleted": deleted,
            "orphaned": orphaned,
            "live_orders_forced": int(live) if force else 0,
            # Object keys, not contents. Written here because `admin_audit_log`
            # carries no FK to `restaurants` and therefore survives — so if the
            # blob deletion below fails, the only durable record of what is left
            # in the bucket is this row.
            "kyc_blobs": list(blobs),
        },
    )

    summary = RestaurantDeleted(
        id=restaurant_id,
        slug=restaurant.slug,
        name=restaurant.name,
        deleted=deleted,
        orphaned=orphaned,
    )

    await db.delete(restaurant)
    await db.commit()
    log.warning(
        "restaurant %s (%s) hard-deleted by admin:%s — %s",
        restaurant_id, summary.slug, actor.id, deleted,
    )

    # ⚠️ AFTER THE COMMIT, AND BEST-EFFORT, AND THAT ORDER IS THE SAFE ONE.
    # Deleting the files first would destroy a live restaurant's documents if
    # the transaction then rolled back — unrecoverable. Doing it after leaves,
    # at worst, a file nobody references, which the audit row above names well
    # enough to clean up by hand. One of those failures is recoverable and the
    # other is not.
    for blob in blobs:
        try:
            await delete_blob(blob)
        except Exception:  # noqa: BLE001 — the restaurant is already gone
            log.exception(
                "KYC OBJECT LEFT IN THE BUCKET: %s, from deleted restaurant %s. "
                "It is named in admin_audit_log; remove it by hand.",
                blob, restaurant_id,
            )

    return summary


# -------------------------------------------------------------- delivery wallet
#
# Courier delivery is prepaid. These two routes are what puts a restaurant onto
# that model and what corrects it afterwards; the restaurant's own view and its
# top-ups live on the tenant-scoped router in `app/api/wallet.py`.
#
# ⚠️ OPENING A WALLET IS A BILLING DECISION, so it is a deliberate staff action
# rather than something that happens on a restaurant's first top-up. Nobody
# should discover they are on a new billing model because somebody clicked pay.


@router.get(
    "/restaurants/{restaurant_id}/wallet", response_model=WalletOut | None
)
async def read_wallet(restaurant_id: int, db: SessionDep) -> WalletOut | None:
    """One restaurant's wallet, or null when it has none.

    ⚠️ NULL RATHER THAN AN EMPTY WALLET. "Never put on the prepaid model" and
    "on it and spent out" are different facts with different next actions, and
    a zero balance would show the second when the first is true. Separate from
    the tenant-scoped `GET /api/wallet`, which answers for the caller's own
    restaurant and cannot answer for somebody else's.
    """
    await _restaurant(db, restaurant_id)
    wallet = await wallet_for(db, restaurant_id)
    return None if wallet is None else await wallet_view(db, wallet)


@router.post(
    "/restaurants/{restaurant_id}/wallet",
    response_model=WalletOut,
    status_code=status.HTTP_201_CREATED,
)
async def open_wallet(
    restaurant_id: int, db: SessionDep, actor: SuperAdmin
) -> WalletOut:
    """Put a restaurant onto prepaid courier delivery. Idempotent.

    From this point the restaurant must keep the wallet funded to dispatch, and
    cannot switch to its own rider until the balance is spent. Both are real
    constraints on their business, which is why this is audited.
    """
    await _restaurant(db, restaurant_id)

    existed = await wallet_for(db, restaurant_id) is not None
    wallet = await wallet_service.open_wallet(db, restaurant_id)
    if not existed:
        record(
            db,
            actor=actor,
            action="wallet.opened",
            target_type="restaurant",
            target_id=restaurant_id,
            detail={"balance_paise": wallet.balance_paise},
        )
    await db.commit()
    await db.refresh(wallet)
    return await wallet_view(db, wallet)


@router.post(
    "/restaurants/{restaurant_id}/wallet/adjust", response_model=WalletOut
)
async def adjust_wallet(
    restaurant_id: int, body: AdjustIn, db: SessionDep, actor: SuperAdmin
) -> WalletOut:
    """Move a balance by hand, in either direction, with a reason.

    ⚠️ NOT THE TOP-UP PATH. Money arrives through Razorpay's webhook, which is
    the only thing that can prove it did. This is the thing every ledger needs
    and no gateway provides: a refund that was agreed off-platform, goodwill
    after a courier failure, or correcting an entry that was wrong.
    """
    await _restaurant(db, restaurant_id)

    wallet = await wallet_for(db, restaurant_id)
    if wallet is None:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            "This restaurant has no delivery wallet. Open one first.",
        )

    try:
        entry = await wallet_service.adjust(
            db, wallet, body.amount_paise, note=body.note
        )
    except wallet_service.WalletError as exc:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)
        ) from exc

    record(
        db,
        actor=actor,
        action="wallet.adjusted",
        target_type="restaurant",
        target_id=restaurant_id,
        detail={
            "amount_paise": str(body.amount_paise),
            "balance_after_paise": str(entry.balance_after_paise),
            "note": body.note,
        },
    )
    await db.commit()
    await db.refresh(wallet)
    return await wallet_view(db, wallet)


# ------------------------------------------------------------ delivery partners
#
# Who a self-delivery restaurant sends orders to. Nested under the restaurant
# because a rider belongs to exactly one and the tenant check is then the path
# itself — `_restaurant` 404s for a restaurant that does not exist, and every
# query below is scoped by the id it validated.
#
# ⚠️ HERE AND NOT IN THE MERCHANT CONSOLE, matching where the `self_delivery`
# switch already lives (README §56). One rider list is not worth a console page
# nobody asked for; when the console grows an operations screen this moves and
# the model does not.


async def _partner(
    db: AsyncSession, restaurant_id: int, partner_id: int
) -> DeliveryPartner:
    """One rider, or 404.

    ⚠️ SCOPED BY RESTAURANT, NOT JUST BY ID. A bare `db.get(partner_id)` would
    let a staff member edit another restaurant's rider through a URL that looks
    tenant-scoped, and 404 rather than 403 for both "no such rider" and "not
    this restaurant's" is the rule the rest of this file follows.
    """
    partner = (
        await db.execute(
            select(DeliveryPartner).where(
                DeliveryPartner.id == partner_id,
                DeliveryPartner.restaurant_id == restaurant_id,
            )
        )
    ).scalar_one_or_none()
    if partner is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No such delivery partner.")
    return partner


@router.get(
    "/restaurants/{restaurant_id}/partners", response_model=list[PartnerOut]
)
async def list_partners(
    restaurant_id: int, db: SessionDep
) -> list[DeliveryPartner]:
    """Every rider, active or not.

    Deactivated ones are returned rather than filtered out: they are what the
    console needs to show in order to offer "reactivate", and a rider who is off
    this week is not the same fact as one who never existed.
    """
    await _restaurant(db, restaurant_id)
    return list(
        (
            await db.execute(
                select(DeliveryPartner)
                .where(DeliveryPartner.restaurant_id == restaurant_id)
                .order_by(
                    DeliveryPartner.active.desc(), DeliveryPartner.created_at
                )
            )
        )
        .scalars()
        .all()
    )


@router.post(
    "/restaurants/{restaurant_id}/partners",
    response_model=PartnerOut,
    status_code=status.HTTP_201_CREATED,
)
async def add_partner(
    restaurant_id: int, body: PartnerCreate, db: SessionDep, actor: SuperAdmin
) -> DeliveryPartner:
    """Register a rider.

    ⚠️ A REPEATED NUMBER REACTIVATES RATHER THAN 409s. `uq_partner_phone` makes
    a second row impossible, and the realistic way somebody hits it is
    re-adding a rider who was deactivated last month — for whom the right
    answer is "they are back", not an error about a row the console never
    showed them. A number that is already ACTIVE is a genuine duplicate and is
    refused, because silently succeeding would suggest something changed.
    """
    await _restaurant(db, restaurant_id)

    existing = (
        await db.execute(
            select(DeliveryPartner).where(
                DeliveryPartner.restaurant_id == restaurant_id,
                DeliveryPartner.phone == body.phone,
            )
        )
    ).scalar_one_or_none()

    if existing is not None and existing.active:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            f"{existing.name} is already registered on this number.",
        )

    if existing is not None:
        existing.active = True
        existing.name = body.name
        partner = existing
        action = "partner.reactivated"
    else:
        partner = DeliveryPartner(
            restaurant_id=restaurant_id, name=body.name, phone=body.phone
        )
        db.add(partner)
        action = "partner.added"

    await db.flush()
    record(
        db,
        actor=actor,
        action=action,
        target_type="delivery_partner",
        target_id=partner.id,
        detail={"restaurant_id": restaurant_id, "name": partner.name},
    )
    await db.commit()
    await db.refresh(partner)
    return partner


@router.patch(
    "/restaurants/{restaurant_id}/partners/{partner_id}", response_model=PartnerOut
)
async def update_partner(
    restaurant_id: int,
    partner_id: int,
    body: PartnerUpdate,
    db: SessionDep,
    actor: SuperAdmin,
) -> DeliveryPartner:
    """Rename, renumber, or take a rider off the roster.

    ⚠️ CHANGING THE NUMBER DOES NOT REDIRECT A LINK ALREADY SENT.
    `delivery_runs.partner_phone` snapshots what was messaged, exactly as
    `orders.delivery_address_text` snapshots where an order went, so correcting
    a typo tomorrow does not rewrite who was actually contacted today.
    """
    await _restaurant(db, restaurant_id)
    partner = await _partner(db, restaurant_id, partner_id)

    sent = {k: v for k, v in body.model_dump(exclude_unset=True).items()
            if v is not None}
    before = {field: getattr(partner, field) for field in sent}

    if "phone" in sent and sent["phone"] != partner.phone:
        clash = (
            await db.execute(
                select(DeliveryPartner).where(
                    DeliveryPartner.restaurant_id == restaurant_id,
                    DeliveryPartner.phone == sent["phone"],
                    DeliveryPartner.id != partner.id,
                )
            )
        ).scalar_one_or_none()
        if clash is not None:
            raise HTTPException(
                status.HTTP_409_CONFLICT,
                f"{clash.name} already has that number.",
            )

    for field, value in sent.items():
        setattr(partner, field, value)

    moved = changed_fields(before, sent)
    if moved:
        record(
            db,
            actor=actor,
            action="partner.updated",
            target_type="delivery_partner",
            target_id=partner.id,
            detail={"restaurant_id": restaurant_id, **moved},
        )

    await db.commit()
    await db.refresh(partner)
    return partner


@router.delete(
    "/restaurants/{restaurant_id}/partners/{partner_id}", response_model=PartnerOut
)
async def remove_partner(
    restaurant_id: int, partner_id: int, db: SessionDep, actor: SuperAdmin
) -> DeliveryPartner:
    """Take a rider off the roster. DEACTIVATES; never deletes.

    ⚠️ A DELETE THAT DOES NOT DELETE, and the verb is the honest one for what
    the console is asking. `delivery_runs.partner_id` is `ON DELETE SET NULL`,
    so a real delete would quietly anonymise every delivery this person ever
    made — and "who carried order ND4K2P9" is the question asked when something
    went wrong with it. The row stays; `active` is what the offer path reads.
    """
    await _restaurant(db, restaurant_id)
    partner = await _partner(db, restaurant_id, partner_id)

    if partner.active:
        partner.active = False
        record(
            db,
            actor=actor,
            action="partner.deactivated",
            target_type="delivery_partner",
            target_id=partner.id,
            detail={"restaurant_id": restaurant_id, "name": partner.name},
        )
        await db.commit()
        await db.refresh(partner)
    return partner


@router.put(
    "/restaurants/{restaurant_id}/delivery/partner",
    response_model=DeliverySettingsOut,
)
async def connect_restaurant_partner(
    restaurant_id: int,
    body: PartnerConnectIn,
    db: SessionDep,
    actor: SuperAdmin,
) -> DeliverySettingsOut:
    """Attach a restaurant's own Pidge account, from the staff console.

    ⚠️ THIS EXISTS BECAUSE A REP CANNOT USE THE OWNER'S ROUTE.
    `PUT /api/delivery/partner` is scoped by `RestaurantId`, which reads
    `user.restaurant_id` — and a NOKVO staff account has none, so the rep who
    just onboarded a restaurant would get a 409 from the one endpoint that could
    finish the job. Same reason `app/api/places.py` refuses that dependency.

    ⚠️ AND IT IS THE SAME FUNCTION, NOT A SECOND COPY. `courier.connect_pidge`
    holds the probe-before-write rule (§73.4); duplicating it here would be a
    second place to forget that a credential must be proven before it is stored.
    Only how the tenant is established differs: a path id plus `SuperAdmin`
    rather than the caller's own link.

    ⚠️ WHY A REP TYPES THIS AT ALL. §73.1's model is that the restaurant owns and
    funds its own Pidge account and NOKVO never touches the money — but NOKVO
    does hold the credentials to book with, and the moment to collect them is
    while the owner is standing there. Pidge refuses to book against an empty
    wallet, so a restaurant that leaves onboarding unconnected is one that looks
    live and fails on its first order.
    """
    await _restaurant(db, restaurant_id)
    return await connect_pidge(
        db, restaurant_id=restaurant_id, body=body, actor=actor
    )


@router.get("/restaurants/{restaurant_id}/whatsapp", response_model=ConnectionOut)
async def get_connection(restaurant_id: int, db: SessionDep) -> ConnectionOut:
    """One restaurant's connection.

    Separate from the restaurant detail rather than nested inside it: the two
    are read at different moments — the details are edited, the connection is
    watched — and folding them together would refetch a Graph-derived row every
    time somebody opened an edit form.
    """
    await _restaurant(db, restaurant_id)
    return connection_out(await OnboardingService(db).get(restaurant_id))


@router.post(
    "/restaurants/{restaurant_id}/whatsapp/retry", response_model=ConnectionOut
)
async def retry_activation(
    restaurant_id: int, db: SessionDep, actor: SuperAdmin
) -> ConnectionOut:
    """Finish a connection that stalled after the grant was stored.

    No second popup: the token is already encrypted on the row, which is the
    whole reason `onboard` commits it before subscribing.
    """
    await _restaurant(db, restaurant_id)
    service = OnboardingService(db)
    account = await service.get(restaurant_id)
    if account is None:
        raise HTTPException(
            status.HTTP_409_CONFLICT, "This restaurant has no WhatsApp connection."
        )

    try:
        await service.activate(account, actor=f"admin:{actor.id}")
    except OnboardingError as exc:
        raise _fail(exc) from None

    await db.refresh(account)
    return connection_out(account)


@router.delete("/restaurants/{restaurant_id}/whatsapp", response_model=ConnectionOut)
async def disconnect(
    restaurant_id: int, db: SessionDep, actor: SuperAdmin
) -> ConnectionOut:
    """Retire a connection. The row is kept — it is the audit trail."""
    await _restaurant(db, restaurant_id)
    service = OnboardingService(db)
    account = await service.get(restaurant_id)
    if account is None:
        raise HTTPException(
            status.HTTP_409_CONFLICT, "This restaurant has no WhatsApp connection."
        )

    await service.disconnect(account, actor=f"admin:{actor.id}")
    record(
        db,
        actor=actor,
        action="whatsapp.disconnected",
        target_type="restaurant",
        target_id=restaurant_id,
        detail={"waba_id": account.waba_id},
    )
    await db.commit()
    await db.refresh(account)
    return connection_out(account)


# --------------------------------------------------- importing a PDF menu
#
# THE SAME HANDLERS THE MERCHANT ROUTER MOUNTS, reached the other way round: a
# rep is not the tenant, so `restaurant_id` comes from the path and the staff
# gate on this router is what authorises it. `app/menu/routes.py` holds the
# bodies precisely so these two families cannot drift apart in their
# authorisation.
#
# A rep sitting in the restaurant with the menu in hand is the person best
# placed to do this, which is why it exists on this side at all.


@router.post(
    "/restaurants/{restaurant_id}/menu-imports",
    response_model=ImportOut,
    status_code=status.HTTP_201_CREATED,
)
async def staff_create_menu_import(
    restaurant_id: int,
    db: SessionDep,
    background: BackgroundTasks,
    actor: SuperAdmin,
    file: UploadFile = File(...),
) -> ImportOut:
    return await imports.create_import(db, restaurant_id, file, background, actor.id)


@router.post(
    "/restaurants/{restaurant_id}/menu-json", response_model=MenuJSONResult
)
async def staff_import_menu_json(
    restaurant_id: int,
    db: SessionDep,
    actor: SuperAdmin,
    payload: Annotated[object, Body()],
) -> MenuJSONResult:
    """Paste a restaurant's menu during onboarding.

    The same function the console calls, mounted here so a rep can fill a menu
    before the owner has ever signed in — which is the whole point of doing it
    at onboarding rather than leaving it for later.
    """
    await _restaurant(db, restaurant_id)
    result = await imports.import_json(db, restaurant_id, payload)
    record(
        db,
        actor=actor,
        action="menu.json_imported",
        target_type="restaurant",
        target_id=restaurant_id,
        detail={"added": result.added, "skipped": result.skipped},
    )
    await db.commit()
    return result


@router.get(
    "/restaurants/{restaurant_id}/menu-imports", response_model=list[ImportRow]
)
async def staff_list_menu_imports(
    restaurant_id: int, db: SessionDep
) -> list[ImportRow]:
    await _restaurant(db, restaurant_id)
    return await imports.list_imports(db, restaurant_id)


@router.get(
    "/restaurants/{restaurant_id}/menu-imports/{import_id}", response_model=ImportOut
)
async def staff_get_menu_import(
    restaurant_id: int, import_id: int, db: SessionDep
) -> ImportOut:
    return await imports.get_import(db, restaurant_id, import_id)


@router.patch(
    "/restaurants/{restaurant_id}/menu-imports/{import_id}/items/{item_id}",
    response_model=ImportOut,
)
async def staff_update_menu_import_item(
    restaurant_id: int,
    import_id: int,
    item_id: int,
    body: ImportItemUpdate,
    db: SessionDep,
) -> ImportOut:
    return await imports.update_item(db, restaurant_id, import_id, item_id, body)


@router.post(
    "/restaurants/{restaurant_id}/menu-imports/{import_id}/decide-all",
    response_model=ImportOut,
)
async def staff_decide_all_menu_import_items(
    restaurant_id: int, import_id: int, body: BulkDecision, db: SessionDep
) -> ImportOut:
    return await imports.decide_all(db, restaurant_id, import_id, body)


@router.post(
    "/restaurants/{restaurant_id}/menu-imports/{import_id}/publish",
    response_model=PublishOut,
)
async def staff_publish_menu_import(
    restaurant_id: int, import_id: int, db: SessionDep, actor: SuperAdmin
) -> PublishOut:
    result = await imports.publish_import(db, restaurant_id, import_id)
    record(
        db,
        actor=actor,
        action="menu.imported",
        target_type="restaurant",
        target_id=restaurant_id,
        detail={"import_id": import_id, "items": result.items_created},
    )
    await db.commit()
    return result


@router.delete(
    "/restaurants/{restaurant_id}/menu-imports/{import_id}",
    status_code=status.HTTP_204_NO_CONTENT,
)
async def staff_discard_menu_import(
    restaurant_id: int, import_id: int, db: SessionDep
) -> None:
    await imports.discard_import(db, restaurant_id, import_id)
