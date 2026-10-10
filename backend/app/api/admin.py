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

import json
import logging
from datetime import datetime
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
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.billing import golive
from app.core.admin import SuperAdmin, require_superadmin
from app.core.audit import changed_fields, record
from app.api.courier import connect_pidge
from app.api.settlement import BANK_FIELDS, check_bank_change, register_vendor as _register_vendor
from app.api.wallet import _view as wallet_view
from app.schemas.courier import DeliverySettingsOut, PartnerConnectIn
from app.schemas.wallet import AdjustIn, WalletOut
from app.wallet import service as wallet_service
from app.wallet.service import wallet_for
from app.core.db import as_utc, get_session
from app.identity.owner import SIGNS_IN, provision_owner
from app.menu import routes as imports
from app.core.storage import delete_blob
from app.models import (
    MAX_PAYLOAD_BYTES,
    OnboardingDraft,
    Restaurant,
    RestaurantDocument,
    Subscription,
    SubscriptionStatus,
    User,
    scrub,
)
from app.models import plan as plan_catalog
from app.models.plan import MONTHLY_PAISE
from app.kyc import staging
from app.api import terms as terms_api
from app.models.order import Order, OrderStatus
from app.models.user import UserRole
from app.models.whatsapp import ConnectionStatus, WhatsAppAccount
from app.core.config import settings
from app.onboarding.service import OnboardingError, OnboardingService, PhoneNumberTaken
from app.schemas.admin import (
    ConnectIn,
    ConnectOut,
    OwnerAccountOut,
    RestaurantCreateIn,
    RestaurantCreatedOut,
    TermsLinkOut,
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


# CREATION AND CONNECTION ARE TWO ROUTES AGAIN (§124), AND THE OLD OBJECTION
# TO THAT STILL STANDS — IT WAS TRADED, NOT ANSWERED.
#
# A plain create existed until Embedded Signup landed, and it was deleted
# because it let a rep make a restaurant with no WhatsApp connection: one that
# cannot take an order, occupying a slug, appearing in the list as though it
# were real. Onboarding then became a single atomic call, so an abandoned popup
# left nothing behind.
#
# §124 made payment a hard gate BEFORE Meta's popup, and a payment needs
# something to be paid for. So the half-restaurant is back by choice. What pays
# for it: the row is created shut, it is invisible to diners, and
# `OnboardingReconciler` reaps the ones that never reach `connect`.
#
# See `create_restaurant` and `connect_whatsapp` below.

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

    bank_fields = BANK_FIELDS
    check_bank_change(restaurant, sent)

    for field, value in sent.items():
        setattr(restaurant, field, value)
    _derive_state_code(restaurant)

    # ⚠️ BOTH RULES BELOW ARE CHECKED ON THE RESULTING STATE, NOT ON THE
    # REQUEST BODY. "Switch self-delivery on" and "set the fee" can arrive in
    # either order, in one PATCH or two, and a rule written against `sent` would
    # miss the combination that arrived across both.
    #
    # NULL is the unconfigured state; 0 is a real choice (free delivery) and is
    # accepted. See `Restaurant.self_delivery_per_km_paise`.

    # ⚠️ IT CANNOT BE TURNED OFF AT ALL — README §145. Staff get the same
    # refusal as an owner
    # (`app/api/courier.py:set_mode`) because the hazard is identical and does
    # not care who typed it: with no courier in rotation, `self_delivery =
    # false` dispatches nobody and writes no row saying so.
    if not restaurant.self_delivery:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            "Self-delivery cannot be switched off: NOKVO Dine has no delivery "
            "partners in rotation, so a restaurant with it off would take "
            "orders that nobody is assigned to carry.",
        )

    # ⚠️ NOTHING SEEDS THE RATE ANY MORE, AND §145's SEED IS DELETED RATHER
    # THAN TRANSLATED (README §146). It copied `delivery_fee_paise` into the
    # rider fee, capped — sound while both were "rupees per delivery", and
    # meaningless now that the destination is rupees per KILOMETRE. Carried
    # across as-is it would have set the maximum legal rate on every restaurant
    # advertising ₹10 or more, which is the platform choosing the most
    # expensive option on a kitchen's behalf and billing its diners for it.
    #
    # NULL therefore survives a PATCH untouched, and NULL charges nothing —
    # `app/delivery/pricing.py:self_delivery_fee_paise`. The refusal §145
    # removed stays removed: this endpoint must not 400 on a rename because of
    # a column the request never mentioned. Where somebody DOES choose is the
    # console's delivery page (which opens straight into the editor when the
    # rate is NULL) and the onboarding wizard's money step.

    # ⚠️ §58's WALLET RULE IS GONE FROM HERE TOO, WITH `app/api/courier.py`'s.
    # It refused self-delivery while the delivery wallet held anything, because
    # the balance was prepaid to couriers and had to be spent down first. There
    # is nothing left to spend it on (README §145), so the rule could only ever
    # refuse the one mode that still exists — and it could not even do that,
    # since it fired on the TRANSITION and every restaurant now starts on the
    # far side of it.
    #
    # A positive balance is now money owed back. Migration `c81f4a27e6d3`
    # refuses to run while one exists, which is the guard that replaced this.

    moved = changed_fields(before, sent)
    # Bank details must never be copied into the general staff audit log.
    for field in bank_fields & moved.keys():
        moved[field] = {"changed": True}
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
    await _register_vendor(db, restaurant)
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
    "/restaurants",
    response_model=RestaurantCreatedOut,
    status_code=status.HTTP_201_CREATED,
)
async def create_restaurant(
    body: RestaurantCreateIn, db: SessionDep, actor: SuperAdmin
) -> RestaurantCreatedOut:
    """Create a restaurant, shut, with a plan it has not paid for yet.

    ⚠️ THIS ROUTE EXISTED, WAS DELETED, AND IS BACK FOR A DIFFERENT REASON.
    The original plain-create let a rep make a restaurant with no WhatsApp
    connection — a restaurant that cannot take an order, occupying a slug and
    appearing in the list as though it were real. That objection has not gone
    away; §124 accepted it in exchange for a hard payment gate, which needs a
    restaurant to exist before there is anything to charge for.

    So the cost is paid explicitly: this creates a row that is shut, unpaid and
    unconnected, and `OnboardingReconciler` reaps the ones that never get
    further. `POST /restaurants/{id}/whatsapp/connect` is the other half.

    No payment is taken here. A supplied settlement account is registered
    after creation; a provider failure is returned as a warning with the new
    restaurant's identity so onboarding can resume without creating it again.
    """
    # 0. THE CHEAP REFUSALS FIRST.
    #
    # ⚠️ THEY LAND BETTER HERE THAN THEY DID ON THE OLD ROUTE. They used to run
    # before Meta was called, because Meta's `code` is single-use and spending
    # it on an answerable request costs the owner another trip through the
    # popup. They now run before MONEY MOVES, which is the same argument with
    # more at stake: a refusal after ₹7,500 has been collected is a refund
    # conversation, and there is no refund surface.
    # ⚠️ **A TRIAL HAS NO PLAN TO RESOLVE (§215), AND `RestaurantCreateIn` HAS
    # ALREADY REFUSED ONE.** The row still needs a code — the column is not
    # nullable and there is no "no plan" plan — so it is seeded with the trial's
    # own, which is what `start_trial` writes a few lines below anyway. Reading
    # `body.plan_code` here would be reading a field the validator guarantees is
    # None.
    if body.free_trial:
        from app.billing.trial import TRIAL_PLAN_CODE

        plan = plan_catalog.BY_CODE[TRIAL_PLAN_CODE]
    else:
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

    # ⚠️ EXPLICIT FALSE ONLY — `None` MEANS "OMITTED", NOT "OFF". README §145
    # left in-house as the only mode, and `Restaurant.self_delivery` therefore
    # defaults true, so an onboarding payload that says nothing about delivery
    # is asking for the default and is fine. One that asks for it OFF is asking
    # for a restaurant whose orders nobody will be assigned to carry.
    if body.restaurant.self_delivery is False:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY,
            "Self-delivery cannot be switched off: NOKVO Dine has no delivery "
            "partners in rotation, so a restaurant with it off would take "
            "orders that nobody is assigned to carry.",
        )

    # NULL is the unconfigured state; 0 is a real choice (free delivery). A row
    # created with the rate NULL charges nothing for delivery until somebody
    # sets one — `app/delivery/pricing.py:self_delivery_fee_paise`.
    #
    # ⚠️ §145's SEED IS GONE RATHER THAN CARRIED OVER (README §146), HERE AND IN
    # `update_restaurant`. It copied `delivery_fee_paise` in, which was one flat
    # fee standing in for another; the column now holds rupees per KILOMETRE,
    # and the same copy would hand the maximum legal rate to every restaurant
    # advertising ₹10 or more. Charging nothing until a person chooses is the
    # error this codebase prefers — "charging a diner an invented number is
    # worse than charging nothing" (`app/cart/service.py`).
    #
    # A 422 is still wrong for the same reason it was under §145: a caller that
    # legitimately omits the field would start failing on a rule about money it
    # has no opinion on. The wizard MAKES somebody answer
    # (`onboarding/draft.ts` validates the money step), which is where "choose
    # deliberately" belongs — in front of the person choosing.
    fields = body.restaurant.model_dump(exclude_unset=True, exclude={"name", "slug"})
    restaurant = Restaurant(
        name=body.restaurant.name,
        slug=body.restaurant.slug or derive_slug(body.restaurant.name),
        business_type=body.business_type,
        **{k: v for k, v in fields.items() if v is not None},
    )
    _derive_state_code(restaurant)
    # ⚠️ CREATED SHUT, AND NOW FOR TWO REASONS. The owner has not agreed to
    # anything — the terms link below goes to their phone — and nobody has paid.
    # `app/billing/golive.py` holds both conditions and opens the kitchen when
    # whichever of them arrives second lands.
    restaurant.accepts_orders = False
    db.add(restaurant)
    try:
        await db.flush()

        db.add(
            Subscription(
                restaurant_id=restaurant.id,
                plan_code=plan.code,
                term_months=plan.months,
                # ⚠️ WHAT THE REP AGREED, FALLING BACK TO THE LIST PRICE.
                # `RestaurantCreateIn` has already refused anything outside
                # ₹2,500–₹7,500, so this is a bound number by the time it gets
                # here; omitted means nobody negotiated, which is what every
                # restaurant signed up for before a rep could.
                #
                # ⚠️ **EXCEPT ON A TRIAL, WHERE IT IS 0 AND 0 MEANS "NEVER
                # AGREED" (§215).** A trial is sold without a price, and the
                # column is not nullable, so some number has to sit here until
                # somebody converts. The list price is the dangerous choice:
                # `monthly_paise` is read straight onto the mandate by
                # `billing/service.py:consent_form` and frozen for the whole
                # term, so a forgotten conversion would debit ₹7,500 a month
                # that nobody ever said out loud — the exact "pre-filled
                # ceiling a rep can tab past" the wizard refuses to show.
                #
                # 0 cannot do that, and cannot be mistaken for a deal either:
                # `monthly_within_bounds` refuses it, so it is outside the range
                # a rep is allowed to agree, and `consent_form` now declines to
                # build a mandate from a price that fails those bounds. It is
                # also the honest figure while the trial runs — a trialling
                # restaurant pays nothing a month.
                monthly_paise=0 if body.free_trial else (body.monthly_paise or MONTHLY_PAISE),
                status=SubscriptionStatus.pending_mandate,
                # Cashfree is the production subscription gateway. PayU remains
                # available for explicit test deployments during the migration.
                gateway=(
                    "cashfree"
                    if settings.is_production
                    else "payu"
                    if settings.payu_mode == "live"
                    or (
                        settings.payu_key
                        and settings.payu_salt
                        and not settings.cashfree_app_id
                        and not settings.cashfree_webhook_secret
                    )
                    else "cashfree"
                ),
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
                    # rep who uploaded them is not the check.
                )
            )

        # ⚠️ AFTER THE SUBSCRIPTION EXISTS, BECAUSE A TRIAL ATTACHES TO ONE.
        # `plan_code` above records what the rep sold; the trial overwrites it
        # with what a trial grants, and the owner picks again at checkout.
        #
        # ⚠️ **"EXISTS" MEANS FLUSHED, AND THIS SESSION DOES NOT AUTOFLUSH.**
        # The `db.add` above leaves the row pending, where no `SELECT` can find
        # it — so being below that line is not on its own enough. `start_trial`
        # flushes before it looks, which is why this reads as though ordering
        # were sufficient; do not "tidy" that flush away on the strength of
        # this comment.
        #
        # ⚠️ AND IT OPENS NOTHING BY ITSELF. `ready_to_open` still takes BOTH
        # facts, and the terms link below has not even been sent yet — whichever
        # of the two lands second opens the kitchen, which is the property
        # `golive.py` exists to keep.
        if body.free_trial:
            from app.billing import trial as trial_service

            try:
                await trial_service.start_trial(db, restaurant)
            except trial_service.TrialRefused as exc:
                # A fresh restaurant cannot normally refuse, so this is a
                # genuine 422 rather than a state to paper over.
                raise HTTPException(
                    status.HTTP_422_UNPROCESSABLE_ENTITY, str(exc)
                ) from None

        terms_token, _ = await terms_api.mint(db, restaurant, sent_by_user_id=actor.id)

        record(
            db,
            actor=actor,
            action="restaurant.created",
            target_type="restaurant",
            target_id=restaurant.id,
            detail={
                "slug": restaurant.slug,
                "plan": plan.code,
                # Kinds, never blob names: the audit log is read during
                # incidents and should not be a directory of object keys.
                "documents": sorted(k.value for k in present),
            },
        )
        await db.commit()
    except IntegrityError:
        await db.rollback()
        await _discard_staged(staged)
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            f"A restaurant already uses the slug "
            f"{body.restaurant.slug or derive_slug(body.restaurant.name)!r}.",
        ) from None

    await db.refresh(restaurant)
    # ⚠️ AFTER THE RESTAURANT EXISTS, AND IT MUST NOT UNDO IT. Onboarding has
    # already written documents, a subscription and a terms token. Return the
    # identity even when registration fails, so the next save is a PATCH.
    settlement_warning = None
    try:
        await _register_vendor(db, restaurant)
    except HTTPException as exc:
        if exc.status_code != status.HTTP_503_SERVICE_UNAVAILABLE:
            raise
        # Creation already committed. Return its identity and terms link so
        # the wizard can resume against this row instead of creating another.
        settlement_warning = str(exc.detail)
    return RestaurantCreatedOut(
        restaurant=RestaurantDetail.model_validate(restaurant),
        settlement_warning=settlement_warning,
        terms_url=terms_api.link_for(terms_token) if terms_token else None,
        plan_code=plan.code,
        # ⚠️ WHAT WILL ACTUALLY BE CHARGED, NOT THE LIST PRICE. The pay step
        # renders this number and the owner reads it seconds before authorising
        # a mandate for it — a screen showing ₹7,500 over a ₹2,500 deal is the
        # one place that discrepancy would be noticed too late to be a typo.
        #
        # ⚠️ AND 0 ON A TRIAL, MATCHING THE ROW. Nothing is charged, so the
        # honest figure is nothing; the create step reads this to say so.
        monthly_paise=0 if body.free_trial else (body.monthly_paise or MONTHLY_PAISE),
        term_months=plan.months,
    )


@router.post(
    "/restaurants/{restaurant_id}/terms", response_model=TermsLinkOut
)
async def resend_terms(
    restaurant_id: int, db: SessionDep, actor: SuperAdmin
) -> TermsLinkOut:
    """Mint a fresh acceptance link for a restaurant that already exists.

    ⚠️ **THIS ROUTE IS THE ANSWER TO A MESSAGE THE PRODUCT HAS BEEN GIVING SINCE
    §124 (README §208).** `app/api/terms.py` tells an owner holding a dead link
    *"Ask your NOKVO rep to send a new one"* — in three places — and until now
    nothing could. `terms_api.mint` was called from `create_restaurant` and
    nowhere else, so the plaintext existed for exactly one response: a rep who
    closed the tab, or an owner whose 24 hours ran out, left a restaurant that
    was paid for, connected, and permanently shut. The only remedy was SQL.

    ⚠️ **`mint` ALREADY REPLACES RATHER THAN ADDS, WHICH IS WHY THIS IS SAFE TO
    CALL TWICE.** "Two live links would mean revoking one revoked nothing, and
    it would also make 'was this accepted?' a question with two possible rows
    behind it." The previous token stops working the moment this returns.

    ⚠️ **AND AN ALREADY-ACCEPTED AGREEMENT IS REFUSED, NOT RE-MINTED.** `mint`
    returns an empty string for one — "re-sending would invite somebody to
    overwrite a signature that already exists" — and a 409 saying so is a more
    useful answer than a link that would do nothing. The kitchen is already
    open; there is nothing to accept.

    ⚠️ **AUDITED, BECAUSE IT INVALIDATES A LINK SOMEBODY MAY BE HOLDING.** A
    second rep pressing this while the owner is mid-signature breaks that
    signature, and "who re-sent it, and when" is then the only way to explain
    what the owner saw. Same treatment as a settlement account change.
    """
    restaurant = await db.get(Restaurant, restaurant_id)
    if restaurant is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "restaurant not found")

    token, acceptance = await terms_api.mint(
        db, restaurant, sent_by_user_id=actor.id
    )
    if not token:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            f"{restaurant.name} has already accepted the current terms — "
            "there is nothing to send.",
        )

    record(
        db,
        actor=actor,
        action="restaurant.terms_resent",
        target_type="restaurant",
        target_id=restaurant.id,
        detail={
            # ⚠️ NEVER THE TOKEN. It is the authorisation — "32 random bytes,
            # hashed at rest" — and an audit log is read during incidents by
            # more people than can be trusted with somebody's agreement.
            "version": acceptance.version,
            "expires_at": as_utc(acceptance.expires_at).isoformat()
            if acceptance.expires_at
            else None,
        },
    )
    await db.commit()
    log.info(
        "user %s re-sent the terms link for restaurant %s", actor.id, restaurant.id
    )
    return TermsLinkOut(
        terms_url=terms_api.link_for(token),
        expires_at=as_utc(acceptance.expires_at),
    )


@router.post(
    "/restaurants/{restaurant_id}/whatsapp/connect", response_model=ConnectOut
)
async def connect_whatsapp(
    restaurant_id: int, body: ConnectIn, db: SessionDep, actor: SuperAdmin
) -> ConnectOut:
    """Link the WABA to a restaurant that already exists and has paid.

    THE ORDER IS STILL THE DESIGN, JUST ACROSS TWO CALLS. Meta is called only
    after the payment gate has been satisfied, so a single-use `code` is never
    spent on a restaurant that cannot trade. The token is then committed BEFORE
    the subscribe and register calls, so a failure after that point leaves a
    connection that can be finished with `retry` rather than a spent code and
    nothing to show for it.

    IT ALSO CREATES THE OWNER'S CONSOLE ACCOUNT, and this is the only place
    that can. Owners cannot sign up — they sign in with Facebook or not at all
    (README §40) — so the single moment NOKVO holds proof of who the owner is is
    the popup they just completed. `provision_owner` reports rather than raises:
    a restaurant whose owner account could not be made is still connected and
    still takes orders, and throwing away a working WABA and a spent code over
    it would be the worse outcome.
    """
    restaurant = await _restaurant(db, restaurant_id)
    service = OnboardingService(db)

    # ⚠️ THE HARD GATE, AND IT LIVES HERE RATHER THAN IN THE WIZARD. A frontend
    # check is a convenience; this is the one that holds when somebody calls the
    # API directly. §124 made plan choice and a collected payment a required
    # onboarding step, and Meta's popup is the step that would otherwise make a
    # restaurant real.
    subscription = await db.scalar(
        select(Subscription).where(Subscription.restaurant_id == restaurant_id)
    )
    # ⚠️ **`entitled`, NOT `paid`, AND THE DIFFERENCE WAS A DEAD TRIAL (§216).**
    # `paid()` means "money has actually arrived" and is False for a trial by
    # §214's explicit design — so this gate refused the last step of every trial
    # onboarding with "This restaurant has not paid yet", after the rep had
    # already completed Meta's popup. The code is single-use: it was spent on a
    # refusal, and the restaurant sat open with no WhatsApp and no way to get
    # one.
    #
    # A trial exists to let a kitchen trade for a week, and a kitchen with no
    # WABA cannot take an order at all — so a trial that cannot connect is not a
    # trial. `entitled()` is `paid() OR trialling()`, the predicate written for
    # exactly this question, and `why_not` below was ALREADY using it: this gate
    # was the one place still asking the narrower one.
    #
    # ⚠️ DO NOT "FIX" THIS BY WIDENING `paid()`. §124's rule and everything that
    # asks "have they actually paid us" depend on it meaning only that.
    if not golive.entitled(subscription):
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            "This restaurant cannot connect WhatsApp yet. "
            + (
                golive.why_not(terms_accepted=True, subscription=subscription)
                or "Complete the subscription payment first."
            ),
        )

    existing = await db.scalar(
        select(WhatsAppAccount).where(WhatsAppAccount.restaurant_id == restaurant_id)
    )
    if existing is not None:
        # Re-running the popup against a connected restaurant would attach a
        # second WABA; `retry` is the route for finishing a stalled activation.
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            "This restaurant already has a WhatsApp connection. Use retry to "
            "finish a stalled activation, or disconnect it first.",
        )

    # No database writes yet. Nothing changes if this refuses.
    try:
        grant = await service.exchange(
            body.code, waba_hint=body.waba_id, phone_hint=body.phone_number_id
        )
    except OnboardingError as exc:
        raise _fail(exc) from None

    try:
        account = await service.attach(restaurant, grant, actor=f"admin:{actor.id}")
        outcome, owner = await provision_owner(
            db, restaurant, grant.owner_facebook_user_id
        )
        record(
            db,
            actor=actor,
            action="restaurant.connected",
            target_type="restaurant",
            target_id=restaurant.id,
            detail={
                "slug": restaurant.slug,
                "waba_id": grant.waba_id,
                # WHICH account, never the Facebook id behind it.
                "owner_account": outcome.value,
                "owner_user_id": owner.id if owner else None,
            },
        )
        await db.commit()
    except PhoneNumberTaken as exc:
        await db.rollback()
        raise _fail(exc) from None
    except OnboardingError as exc:
        await db.rollback()
        raise _fail(exc) from None

    # The grant is durable now; a failure here is recoverable via retry.
    try:
        await service.activate(account, actor=f"admin:{actor.id}")
    except OnboardingError as exc:
        log.warning("restaurant %s connected but not activated: %s", restaurant.id, exc)

    await db.refresh(restaurant)
    await db.refresh(account)
    if owner is not None:
        await db.refresh(owner)

    return ConnectOut(
        restaurant=RestaurantDetail.model_validate(restaurant),
        whatsapp=connection_out(account),
        owner=OwnerAccountOut(
            outcome=outcome.value,
            can_sign_in=outcome in SIGNS_IN,
            # Named only when the owner can actually use it.
            name=owner.name if (owner is not None and outcome in SIGNS_IN) else None,
        ),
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
    # What this restaurant told US — feedback and feature requests raised from
    # the console. Same reasoning as `support_tickets` one line up, pointing the
    # other way: a request from a business no longer on the platform describes
    # nothing either.
    "restaurant_feedback",
    # The dining-room tables and the QR codes printed on them (§189). They go
    # with the restaurant for `support_tickets`' reason: a code resolving to a
    # kitchen that no longer exists resolves to nothing. Counted because an
    # owner reading the confirmation should see that the floor goes too — the
    # stickers outlive the rows and nothing can reach back to peel them off.
    "restaurant_tables",
    # The visits to those tables and who was at them (§190). Both carry
    # `restaurant_id` directly — `table_sitting_members` denormalises it so the
    # seating lookup on every inbound message needs no join — so `_tally` counts
    # them both. The carts and orders hanging off a sitting are already counted
    # on their own lines above.
    "table_sittings", "table_sitting_members",
    # ⚠️ `payouts` AND `invoices` USED TO BE HERE. Both moved to `_ORPHANS`
    # in README §182 — see the argument there.
    # Permission to market to a diner, and the record of anyone who said STOP.
    #
    # ⚠️ THE CASCADE IS RIGHT AND IT STILL DESERVES THE COUNT. A consent to
    # hear from a restaurant that no longer exists is not a consent to
    # anything, so the rows go. What goes with them is that restaurant's
    # suppression records — which is safe only because `opted_out_anywhere`
    # asks the question ACROSS restaurants, so a diner who opted out anywhere
    # else is still suppressed everywhere. See
    # `app/marketing/consent.py:grant`.
    "diner_marketing_consent",
    # The approval status of this restaurant's marketing templates. The
    # templates themselves live on Meta and go with the WABA; these rows are
    # only our cache of what Meta said about them.
    "marketing_templates",
    # Campaigns and their frozen audiences. ⚠️ THIS IS MONEY — a paid
    # campaign mid-send is destroyed with the restaurant, so the count is
    # what the response and the audit row report. Same reasoning as the
    # wallet tables above. `campaign_recipients` cascades off `campaigns`
    # rather than off the restaurant, so it is not in this tuple — the
    # same shape as `order_items` under `orders`.
    "campaigns",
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
    # The portion ledger. ⚠️ **THIS IS KITCHEN HISTORY, AND THE CASCADE IS
    # STILL RIGHT.** A movement says "3 portions of Chicken Biryani were
    # wasted" about a dish that cascades away in the same statement — there is
    # no dish left for it to be a fact about, so keeping it would orphan a row
    # that nothing can interpret rather than preserve a record anybody could
    # read. Unlike `invoices` and `payouts` below, nothing outside NOKVO can
    # ever ask for it: no tax authority, no settlement, no money.
    #
    # It is COUNTED, though, for the same reason the wallet tables are: a
    # deleted restaurant's response and audit row should say how much was
    # destroyed, and "a day's prep and waste for every dish" is a number an
    # owner may later ask about.
    "inventory_movements",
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
    # ⚠️ **TAX INVOICES SURVIVE, AND THEY USED TO CASCADE.** Their entry in
    # `_CASCADES` said destroying them was "worth reading twice" and then
    # destroyed them anyway — while `app/legal/restaurant-deletion/v1.md` §4.1
    # promised restaurants, in writing, that GST records are retained for up to
    # 8 years. That gap was survivable while the only deleter was a superadmin
    # typing a slug. README §182 adds one that runs UNATTENDED on a timer, 30
    # days after a restaurant leaves, and a scheduled job cannot ship on top of
    # a contradiction like that.
    #
    # `SET NULL` works here only because `invoices` is a snapshot: the
    # supplier's legal name, GSTIN and address are copied onto every row at
    # issue, so an orphan is still a complete and valid document — nulling the
    # FK loses a join, not a fact. `invoice_lines` has no link to `restaurants`
    # at all and cascades off `invoices`, which now survives; they survive with
    # it, which is the point. A document whose lines were deleted would be
    # worse than no document.
    "invoices",
    # ⚠️ SAME CHANGE, SAME REASON. This is money that left NOKVO's bank for
    # somebody else's, and §4.3 of the same policy retains settlement records
    # as "tax, accounting and payment-regulation law requires". `amount_paise`
    # is frozen when the payout is computed, so an orphaned row is still a
    # complete record of one transfer. `payout_items` cascades off `payouts`
    # and survives with it.
    "payouts",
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


# ------------------------------------------------------------ delivery riders
#
# MOVED TO THE MERCHANT CONSOLE — `/api/delivery/riders`, in
# `app/api/courier.py`. The comment that used to sit here said what would end
# it: *"when the console grows an operations screen this moves and the model
# does not."* It has, and it did.
#
# ⚠️ NOT DUPLICATED HERE, DELIBERATELY. A roster a restaurant maintains and a
# roster NOKVO staff can also edit are two sources of truth for one fact, and
# the audit trail stops answering "who added this person". Staff who need to
# see a rider have `delivery_runs` and the audit log; staff who need to CHANGE
# one should be asking the restaurant to.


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


# ------------------------------------------------------- parked onboardings
#
# ⚠️ **A DRAFT IS NOT A RESTAURANT, AND THESE ROUTES MUST NOT BLUR THAT.** §124
# put the first server-side write on the wizard's pay step and these do not move
# it: a row in `onboarding_drafts` holds no slug, takes no name, has no
# subscription, is invisible to diners and to the restaurant list, and cannot
# trade. What they remove is only the browser's monopoly on the twenty minutes
# before that.
#
# See `app/models/onboarding_draft.py` for why the payload is opaque JSON and
# why bank details are stripped on the way in.


class DraftIn(BaseModel):
    """A parked onboarding, as the wizard sends it."""

    #: Omitted to create, present to overwrite. ⚠️ ONE ROUTE FOR BOTH, BECAUSE
    #: THE WIZARD CANNOT USEFULLY TELL THEM APART. A rep who saves, keeps
    #: typing and saves again means "update the thing I parked", and a
    #: create-only route would leave them with four drafts of one restaurant
    #: and no way to know which is current.
    id: int | None = None
    name: str = Field(default="", max_length=120)
    step: str = Field(default="business", max_length=32)
    payload: dict = Field(default_factory=dict)


class DraftOut(BaseModel):
    id: int
    name: str
    step: str
    updated_at: datetime
    #: Who parked it, for a list a colleague may be reading. The id rather than
    #: a name: this is a staff-only surface and a join per row to render
    #: "Asha" is a cost with no reader asking for it yet.
    created_by_user_id: int


class DraftDetailOut(DraftOut):
    """The list entry plus the form state itself, for a resume."""

    payload: dict


def _draft_out(row: OnboardingDraft) -> DraftOut:
    return DraftOut(
        id=row.id,
        name=row.name,
        step=row.step,
        updated_at=as_utc(row.updated_at),
        created_by_user_id=row.created_by_user_id,
    )


@router.get("/onboarding-drafts", response_model=list[DraftOut])
async def list_onboarding_drafts(db: SessionDep, actor: SuperAdmin) -> list[DraftOut]:
    """Every parked onboarding, newest first.

    ⚠️ **NOT FILTERED TO THE CALLER, DELIBERATELY.** Every route here is
    superadmin-only and a superadmin can already read every restaurant, so a
    draft a colleague started is one they may finish — which is the point when
    the rep who began it is on leave and the owner is waiting. `created_by`
    answers "whose visit was this" instead of hiding it.

    ⚠️ AND THE PAYLOAD IS NOT ON THE LIST. It is the whole form state per row;
    sending every one of them to render a list of names would make the
    restaurants page carry a dozen half-filled forms nobody asked to see.
    """
    rows = (
        await db.execute(
            select(OnboardingDraft).order_by(OnboardingDraft.updated_at.desc())
        )
    ).scalars().all()
    return [_draft_out(row) for row in rows]


@router.post(
    "/onboarding-drafts",
    response_model=DraftOut,
    status_code=status.HTTP_200_OK,
)
async def save_onboarding_draft(
    body: DraftIn, db: SessionDep, actor: SuperAdmin
) -> DraftOut:
    """Park an onboarding, or overwrite the one already parked.

    ⚠️ **THE PAYLOAD IS SCRUBBED HERE AND NOT ONLY IN THE BROWSER.** The wizard
    strips bank details before it sends, and this strips them again — the same
    argument `RestaurantCreate._tax_identity_is_complete` makes about its own
    rule: a form is a convenience, this is the boundary, and the route is
    writable by anything holding a staff session.

    ⚠️ AND THE SIZE IS BOUNDED. An unbounded JSON column on a writable route is
    a row somebody can make arbitrarily large, and the ceiling is far above any
    real draft — see `MAX_PAYLOAD_BYTES`.
    """
    payload = scrub(body.payload)
    if len(json.dumps(payload)) > MAX_PAYLOAD_BYTES:
        raise HTTPException(
            status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            "That draft is too large to park. Something is wrong with the "
            "request rather than with the restaurant.",
        )

    if body.id is None:
        row = OnboardingDraft(created_by_user_id=actor.id)
        db.add(row)
    else:
        row = await db.get(OnboardingDraft, body.id)
        if row is None:
            # ⚠️ A 404 RATHER THAN A SILENT CREATE. A rep whose draft was
            # deleted by a colleague mid-visit must be told, not handed a
            # second row that looks like the first and is missing whatever the
            # other save had added.
            raise HTTPException(
                status.HTTP_404_NOT_FOUND,
                "That draft no longer exists. It may have been finished or "
                "deleted — save it as a new draft to keep this work.",
            )

    row.name = body.name.strip()[:120]
    row.step = body.step
    row.payload = payload
    await db.flush()

    # ⚠️ NOT IN `admin_audit_log`. That log is read during incidents and
    # records what happened TO a restaurant; a draft is not one, and a rep
    # pressing save every few minutes would bury the rows somebody is actually
    # looking for.
    await db.commit()
    await db.refresh(row)
    return _draft_out(row)


@router.get("/onboarding-drafts/{draft_id}", response_model=DraftDetailOut)
async def get_onboarding_draft(
    draft_id: int, db: SessionDep, actor: SuperAdmin
) -> DraftDetailOut:
    """One parked onboarding, with its form state, to resume from."""
    row = await db.get(OnboardingDraft, draft_id)
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No such draft.")
    return DraftDetailOut(**_draft_out(row).model_dump(), payload=row.payload)


@router.delete(
    "/onboarding-drafts/{draft_id}", status_code=status.HTTP_204_NO_CONTENT
)
async def delete_onboarding_draft(
    draft_id: int, db: SessionDep, actor: SuperAdmin
) -> None:
    """Throw a parked onboarding away.

    ⚠️ IDEMPOTENT: a draft that is already gone is a 204, not a 404. The
    wizard deletes the draft it resumed from once the restaurant has been
    created, and that call must not fail the visit because a colleague tidied
    up first.
    """
    row = await db.get(OnboardingDraft, draft_id)
    if row is not None:
        await db.delete(row)
        await db.commit()
