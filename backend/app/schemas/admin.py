"""Request and response models for the staff console.

Validation lives here rather than in the routes, matching `schemas/auth.py`, so
the rules appear in the OpenAPI schema and the console can mirror them.

TWO FIELDS ARE DELIBERATELY ABSENT FROM EVERY WRITE MODEL.

`is_demo` — seeded discovery listings carry it (`app/seed_discovery.py` forces
it True on every row it touches) and `app/api/discovery.py` surfaces it so a
diner is never shown a demo kitchen as though it could cook. An API that can
flip it either way is an API that can hide a real restaurant from search, or
offer a diner a restaurant that does not exist. It stays a seed concept.

`slug` on UPDATE — it is an identity, not a label. It names the provider app
during onboarding, it is the `user` parameter on the embed link, and it scopes
every menu and category slug beneath it. Renaming it after onboarding orphans
the provider-side object from the tenant it belongs to. Settable once, at
create, then frozen.
"""

from __future__ import annotations

import re
from datetime import datetime, time
from zoneinfo import available_timezones

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.identity.phone import to_e164
from app.models.document import DocumentKind
from app.models.plan import (
    MIN_MONTHLY_PAISE,
    MONTHLY_PAISE,
    monthly_within_bounds,
)
from app.models.restaurant import (
    BUSINESS_TYPE_COMPANY,
    BUSINESS_TYPE_SOLE_PROPRIETOR,
    BUSINESS_TYPES,
    SELF_DELIVERY_PER_KM_CAP_PAISE,
)
from app.schemas.whatsapp import ConnectionOut
from app.schemas.settlement import BankDetailsIn

SLUG_PATTERN = r"^[a-z0-9][a-z0-9_-]*$"

# Bounds on `restaurants.tags`. See `_RestaurantFields._clean_tags` for why
# these exist at all rather than being left to the column.
MAX_TAGS = 12
MAX_TAG_LENGTH = 24

#: How many pictures a kitchen may add BESIDES its cover.
#:
#: ⚠️ FIVE IS A PRODUCT LIMIT, NOT A STORAGE ONE. Every one of these is fetched
#: over a diner's mobile connection on a page they are waiting on, and the
#: eleventh photograph of a dining room persuades nobody. It is also what keeps
#: the JSON column a bounded value rather than an unbounded one — the argument
#: `MAX_TAGS` makes for the same reason one field down.
MAX_GALLERY = 5
MAX_IMAGE_URL = 500


def derive_slug(name: str) -> str:
    """A URL-safe id from a restaurant's name.

    Same shape as `app/api/menu.py:_unique_slug` so console-created menu rows
    and admin-created restaurants read alike. Uniqueness is the database's job
    — the unique constraint on `restaurants.slug` is what actually decides it.
    """
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:48] or "restaurant"


class _RestaurantFields(BankDetailsIn):
    """Everything a staff member may set, on create or update.

    ⚠️ **`extra="ignore"` IS RESTATED HERE BECAUSE `BankDetailsIn` FORBIDS
    EXTRAS AND PYDANTIC INHERITS `model_config`.** Inheriting the stricter
    setting silently changed a contract this schema has always had: a field
    this model does not know is DROPPED, not refused.

    That is what makes `slug` immutable and `is_demo` unsettable from the API —
    both are simply absent here, so a PATCH naming them changes nothing and
    says so by leaving the value alone. Under `forbid` the same PATCH becomes a
    422, which two tests caught and which would have been a breaking change to
    every console client that round-trips a full object back.

    `BankDetailsIn` keeps `forbid` for its own use on the settlement endpoint,
    where the payload is small, exact, and about a bank account.
    """

    model_config = ConfigDict(extra="ignore")

    cuisine: str | None = Field(default=None, max_length=80)
    hours: str | None = Field(default=None, max_length=80)
    delivery_area: str | None = Field(default=None, max_length=200)

    delivery_fee_paise: int | None = Field(default=None, ge=0)
    min_order_paise: int | None = Field(default=None, ge=0)

    # The column is Numeric(5, 4) — a rate, not a percentage. 0.05, not 5.
    tax_rate: float | None = Field(default=None, ge=0, le=1)
    #: Whether the menu's prices already contain the GST. False adds
    #: `tax_rate` on top; True extracts it from what is already there.
    #: ⚠️ IT NEVER CHANGES WHETHER THERE IS TAX, only where it comes from —
    #: the tax invoice breaks it out either way.
    prices_include_gst: bool | None = None
    prep_time_minutes: int | None = Field(default=None, ge=0, le=600)
    acceptance_sla_minutes: int | None = Field(default=None, ge=1, le=240)

    opens_at: time | None = None
    closes_at: time | None = None
    timezone: str | None = Field(default=None, max_length=48)
    # `"te"` or `"multi"`; None follows DEEPGRAM_LANGUAGE. Which transcription
    # is attempted FIRST for a voice note, not which languages are understood —
    # `app/chat/voice.py` retries with the other when the first is unsure.
    voice_language: str | None = Field(default=None, max_length=8)

    accepts_orders: bool | None = None
    max_concurrent_orders: int | None = Field(default=None, ge=0)

    latitude: float | None = Field(default=None, ge=-90, le=90)
    longitude: float | None = Field(default=None, ge=-180, le=180)

    # How far this kitchen will deliver. Unset means no check at all, which is
    # what every restaurant had before the field existed — see the model
    # comment. Bounded at 100km because a radius larger than that is a typo, not
    # a business decision, and it would silently disable the check it looks like
    # it is configuring.
    delivery_radius_km: float | None = Field(default=None, gt=0, le=100)

    # ----------------------------------------------------------- GST identity
    #
    # ⚠️ ALL THREE, OR NO TAX INVOICE. `app/invoicing/service.py:can_invoice`
    # requires the GSTIN, the legal name AND the registered address, because an
    # incomplete tax invoice is not a lesser document — it is one a recipient
    # cannot rely on. A restaurant that supplies none of them keeps trading and
    # its diners get order receipts.

    #: ⚠️ VALIDATED ON ITS CHECK DIGIT, not just its shape — see the validator
    #: below. A transposed digit produces a DIFFERENT VALID GSTIN belonging to
    #: a real taxpayer, and that number would then be printed on somebody's
    #: dinner bill.
    gstin: str | None = Field(default=None, max_length=20)
    legal_name: str | None = Field(default=None, max_length=160)
    registered_address: str | None = Field(default=None, max_length=400)

    #: The business's PAN, as ten characters — NOT the scanned card.
    #:
    #: ⚠️ THE DOCUMENT AND THE NUMBER ARE DIFFERENT THINGS, and collecting only
    #: the first is what this closes. `DocumentKind.business_pan` has been
    #: compulsory at onboarding since the gate existed, so every restaurant has
    #: the card in private storage — and nothing could ever *query* it, match it
    #: against a GSTIN, or put it on a document, because a JPEG is not a number.
    #: `Restaurant.business_pan` has existed as a column the whole time with
    #: nothing on the platform writing to it.
    #:
    #: Shape-checked only — `app/kyc/pan.py` explains why a checksum here would
    #: be invented rather than verified. The real check is against the GSTIN,
    #: below.
    business_pan: str | None = Field(default=None, max_length=10)

    #: Whether the restaurant declares annual turnover above the GST
    #: registration threshold — ₹20 lakh for a supply of services, which is
    #: what a kitchen selling prepared food is.
    #:
    #: ⚠️ ASKED RATHER THAN COMPUTED, and stored as the declaration it is.
    #: NOKVO cannot see a restaurant's books, and the threshold is ₹10 lakh in
    #: the special category states — so a number would be a guess dressed as a
    #: fact. A yes/no the owner answers is honest and is what the GSTIN rule on
    #: `RestaurantCreate` keys off.
    turnover_above_threshold: bool | None = Field(default=None)

    #: The photograph the kitchen is shown by on the `/dine` marketplace.
    #:
    #: A URL rather than an upload, because the console already has an upload
    #: path for dish photos and this is set once during onboarding from a
    #: picture the restaurant almost always already has online. Length-bounded
    #: at the column width so a paste that is really a data URI fails here with
    #: a message rather than at the database with a 500.
    cover_image_url: str | None = Field(default=None, max_length=MAX_IMAGE_URL)

    #: Up to `MAX_GALLERY` more pictures of the kitchen. Ordered as sent.
    #: Separate from the cover on purpose — see the model column.
    gallery_image_urls: list[str] | None = None

    #: The delivery router off, the restaurant's own rider on.
    self_delivery: bool | None = None

    #: WHO ABSORBS THE GAP BETWEEN `delivery_fee_paise` AND A COURIER'S QUOTE.
    #: False, the default: the diner pays what the courier actually quoted.
    #: True: the diner pays the advertised fee and the RESTAURANT eats the rest.
    #:
    #: ⚠️ REACHABLE FOR THE FIRST TIME HERE. The column has existed since README
    #: §51 with its reasoning written out on the model, and no schema exposed it
    #: — so the subsidy it describes could not be turned on by any caller, and a
    #: restaurant that agreed to a flat fee silently got the metered one. It is
    #: NOT `self_delivery`: a flat fee still routes through a courier, there is
    #: simply somebody absorbing the difference.
    flat_delivery_fee: bool | None = None
    #: What the kitchen charges PER KILOMETRE, in paise (README §146). A rate,
    #: not a bill: what a diner pays is this times the distance to their door.
    #:
    #: ⚠️ CAPPED, AND THE CAP LIVES ON THE MODEL. `le=` reads the constant
    #: rather than repeating 1000, so the bound cannot drift between the
    #: validator, the console and the tests — and the one that drifted upward
    #: would be a real charge on a real diner.
    #:
    #: `None` here means "not being changed by this request", which is the
    #: whole-schema convention; it is `app/api/admin.py` that refuses to leave
    #: the column NULL while `self_delivery` is true.
    self_delivery_per_km_paise: int | None = Field(
        default=None, ge=0, le=SELF_DELIVERY_PER_KM_CAP_PAISE
    )
    whatsapp_phone: str | None = Field(default=None, max_length=20)
    owner_phone: str | None = Field(default=None, max_length=20)

    #: Who answers diners when something goes wrong. One contact, because that
    #: is what a kitchen has; a support team is a table.
    #:
    #: ⚠️ THE EMAIL IS COLLECTED AND NOT YET SENT TO — there is no mail vendor
    #: on this deployment. Recorded from the day the feature ships so the
    #: address is ready when a sender exists, rather than backfilled later.
    support_name: str | None = Field(default=None, max_length=120)
    support_email: str | None = Field(default=None, max_length=200)

    # What the kitchen calls itself. Read by discovery — see the model column.
    tags: list[str] | None = None

    @field_validator("tags")
    @classmethod
    def _clean_tags(cls, value: list[str] | None) -> list[str] | None:
        """Lowercase, de-duplicate, and bound.

        BOUNDED BECAUSE DISCOVERY READS THIS. Every tag becomes another term in
        an `ilike` over the craving-search path, so an unbounded array here is
        an unbounded scan on the surface a diner waits on. `MAX_TAGS` is
        generous for a real kitchen and cheap for the query planner.

        Lowercased and de-duplicated rather than refused, because "Biryani" and
        "biryani" are the same claim about the same restaurant and telling
        somebody off for capitalising is not worth a 422. Order is preserved:
        the first tag a restaurant types is the one it leads with, and a `set`
        would shuffle that for no reason.
        """
        if value is None:
            return None

        seen: dict[str, None] = {}
        for raw in value:
            tag = " ".join(raw.lower().split())[:MAX_TAG_LENGTH].strip()
            if tag:
                seen.setdefault(tag, None)

        if len(seen) > MAX_TAGS:
            raise ValueError(f"at most {MAX_TAGS} tags")
        return list(seen)

    @field_validator("gallery_image_urls")
    @classmethod
    def _clean_gallery(cls, value: list[str] | None) -> list[str] | None:
        """Trim, drop blanks, de-duplicate, bound, and require a real URL.

        ⚠️ BLANKS ARE DROPPED RATHER THAN REFUSED, because the console renders
        five inputs and a restaurant with two photographs leaves three of them
        empty. A 422 on "you sent an empty string" would be the form fighting
        the person filling it in. Order is preserved: the first picture they
        put in is the first one shown, and a `set` would shuffle that.

        ⚠️ THE SCHEME IS CHECKED, AND THAT IS NOT PEDANTRY. These URLs are
        rendered by `next/image` and, unlike a tag, a value that is not a URL
        fails at the browser rather than here — as a broken image on a diner's
        card, days later, with nothing in any log. `javascript:` is refused for
        the reason `components/Markdown.tsx` refuses it in an href.

        De-duplicated because the same picture twice is a gallery bug every
        viewer can see and nobody meant.
        """
        if value is None:
            return None

        seen: dict[str, None] = {}
        for raw in value:
            url = str(raw).strip()
            if not url:
                continue
            if not url.startswith(("http://", "https://")):
                raise ValueError(
                    "each picture must be an http:// or https:// URL"
                )
            if len(url) > MAX_IMAGE_URL:
                raise ValueError(f"a picture URL may be at most {MAX_IMAGE_URL} characters")
            seen.setdefault(url, None)

        if len(seen) > MAX_GALLERY:
            raise ValueError(f"at most {MAX_GALLERY} pictures besides the cover")
        return list(seen)

    @field_validator("timezone")
    @classmethod
    def _known_timezone(cls, value: str | None) -> str | None:
        """Refuse a timezone name Python cannot resolve.

        This is NOT belt-and-braces. `app/orders/admission.py:local_now` falls
        back to UTC on an unknown name rather than raising — deliberately, so a
        misconfigured timezone cannot stop a restaurant taking orders. The
        consequence is that a typo here does not fail anywhere: it silently
        puts a Hyderabad kitchen on UTC, and "is it open?" then answers for the
        wrong half of the day. A kitchen accepting orders at 3am local is the
        exact failure `admission.py` was written to prevent.
        """
        if value is None:
            return None
        if value not in available_timezones():
            raise ValueError(f"unknown timezone {value!r}")
        return value

    @field_validator("voice_language")
    @classmethod
    def _known_voice_language(cls, value: str | None) -> str | None:
        """Refuse anything Deepgram would not accept as a first attempt.

        ⚠️ A TYPO HERE WOULD NOT FAIL LOUDLY EITHER. `voice.transcribe` looks
        the value up in `_FALLBACK` to pick the retry, and an unknown key yields
        None — so "tel" or "hi" would silently mean "one attempt, no fallback",
        and the kitchen would lose the second language without any error saying
        so. The set is small and closed because Deepgram's coverage is: `multi`
        carries Hindi and not Telugu, `te` carries Telugu and nothing else.
        """
        if value is None:
            return None
        if value not in {"multi", "te"}:
            raise ValueError(
                f"unknown voice language {value!r} — expected 'multi' or 'te'"
            )
        return value

    @field_validator("whatsapp_phone", "owner_phone")
    @classmethod
    def _digits_only(cls, value: str | None) -> str | None:
        """E.164 digits, no '+' — the form `wa.me/<number>` wants.

        Stripping rather than refusing a leading '+' would be friendlier and
        wrong: the model comment pins the format because discovery builds a
        handoff link straight from this column, and a '+' produces a link that
        looks right and opens nothing.

        THE COUNTRY CODE IS ADDED, NOT DEMANDED, and that is the fix for a real
        outage. This validator used to accept any 8-15 digits, so a rep typing
        a ten-digit Indian number and a rep typing the same number with its
        country code produced two different values for one human. Both are in
        the production database as of 2026-08-28, on two restaurants owned by
        the same person, and sign-in matched neither reliably. Refusing the
        short form instead would push the problem onto whoever is standing in a
        restaurant with a phone in their hand; `to_e164` completes it.
        """
        if value is None:
            return None
        cleaned = value.strip()
        if not cleaned.isdigit():
            raise ValueError("must be digits only, with no '+' or spaces")
        if not 8 <= len(cleaned) <= 15:
            raise ValueError("must be between 8 and 15 digits")
        return to_e164(cleaned) or cleaned

    @field_validator("gstin")
    @classmethod
    def _gstin(cls, value: str | None) -> str | None:
        """Shape, state code AND check digit — the one place this is enforced.

        ⚠️ REFUSED, NEVER CORRECTED, and the checksum is the point. A GSTIN
        carries its own check digit, so a transposed pair does not produce an
        invalid number — it produces a DIFFERENT VALID ONE, naming a real
        taxpayer who has no idea their registration is on somebody's dinner
        bill. `app/invoicing/gstin.py` holds the arithmetic and the reasoning.

        This is the write boundary, so a number that reaches the database has
        passed it; `invoicing.issue` trusts what it is given rather than
        re-checking on every completion.

        An empty box clears the registration rather than storing "", which is
        what `can_invoice` reads as unregistered.
        """
        from app.invoicing.gstin import InvalidGSTIN, validate

        if value is None:
            return None
        if not value.strip():
            return None
        try:
            return validate(value)
        except InvalidGSTIN as exc:
            raise ValueError(str(exc)) from exc

    @field_validator("business_pan")
    @classmethod
    def _business_pan(cls, value: str | None) -> str | None:
        """Ten characters in the right shape, upper-cased.

        Refused rather than corrected, like the GSTIN above — but for a weaker
        reason, and the difference is worth stating. A GSTIN carries a
        SPECIFIED check digit, so a near-miss is detectably wrong. A PAN's
        tenth character is a check letter whose algorithm was never published,
        so shape is the whole of what this can honestly assert; see
        `app/kyc/pan.py`. The real check is `_pan_matches_gstin` below.

        An empty box clears the number rather than storing "".
        """
        from app.kyc.pan import InvalidPAN, validate

        if value is None:
            return None
        if not value.strip():
            return None
        try:
            return validate(value)
        except InvalidPAN as exc:
            raise ValueError(str(exc)) from exc

    @model_validator(mode="after")
    def _pan_matches_gstin(self):
        """A GSTIN embeds its holder's PAN. If both were sent, they must agree.

        ⚠️ THIS IS THE ONLY REAL VERIFICATION EITHER NUMBER GETS FROM THE OTHER,
        and it is free: characters 3-12 of a GSTIN *are* the PAN. A rep reading
        two laminated cards onto one screen who fat-fingers either one is caught
        here, before both numbers reach a tax invoice.

        ⚠️ ONLY WHEN BOTH ARE IN THE SAME PAYLOAD, which is a real limit and not
        a hole to plug. On PATCH, a field that was not sent means "leave it
        alone" (`app/api/admin.py:update_restaurant`), so a request carrying one
        number cannot see the stored other — and reading the row here to compare
        would make a schema depend on a database session. Onboarding sends both
        together, which is the moment that matters; a later PATCH that breaks
        the pair is caught the next time both are saved from the console form,
        which sends them together too.
        """
        if self.business_pan and self.gstin:
            from app.kyc.pan import gstin_agrees

            if not gstin_agrees(self.business_pan, self.gstin):
                raise ValueError(
                    "The PAN and the GSTIN disagree — a GSTIN's middle ten "
                    "characters are the holder's PAN, and these two are "
                    "different numbers. One of them is mistyped."
                )
        return self

    @field_validator("support_email")
    @classmethod
    def _email(cls, value: str | None) -> str | None:
        """Shape only, and deliberately not more.

        ⚠️ NOT A DELIVERABILITY CHECK. Nothing here can tell whether an address
        receives mail, and a stricter regex would reject real addresses — the
        RFC permits more than people expect. What this catches is the typo that
        is obviously one: a missing `@`, or nothing either side of it.
        """
        if value is None:
            return None
        cleaned = value.strip()
        if not cleaned:
            return None
        local, _, domain = cleaned.partition("@")
        if not local or not domain or "." not in domain:
            raise ValueError("must look like an email address")
        return cleaned


# ------------------------------------------------------------ delivery partners
#
# The riders a self-delivery restaurant sends orders to. These sit beside the
# `self_delivery` switch (README §56) rather than in the merchant console for
# the same reason the switch does: it is one setting, changed rarely, and the
# console has no page it would belong on yet.


class RestaurantDeleted(BaseModel):
    """What a hard delete destroyed, counted before it happened.

    ⚠️ RETURNED BECAUSE THE ROWS ARE GONE AND CANNOT BE COUNTED AFTERWARDS.
    The same numbers go into the audit row, which is the only durable record
    that this restaurant ever existed — `admin_audit_log` has no foreign key to
    `restaurants`, deliberately, so it survives the cascade that removes
    everything else.
    """

    id: int
    slug: str
    name: str
    #: Per-table counts of what the cascade took with it. A dict rather than
    #: named fields because the set of cascading tables is a property of the
    #: schema, not of this endpoint — adding a table with
    #: `ondelete="CASCADE"` should widen this automatically, not need a
    #: matching field here that somebody will forget.
    deleted: dict[str, int]
    #: Rows that SURVIVED with their link nulled (`ondelete="SET NULL"`) —
    #: notifications, outbox events, processed messages. Named separately
    #: because "still there but orphaned" is a different fact from "gone", and
    #: conflating them would misreport what was destroyed.
    orphaned: dict[str, int]


class RestaurantCreate(_RestaurantFields):
    name: str = Field(min_length=1, max_length=120)
    # Optional: derived from the name when absent, so a rep sitting with an
    # owner can type one field and press save.
    slug: str | None = Field(default=None, min_length=1, max_length=64,
                             pattern=SLUG_PATTERN)

    @model_validator(mode="after")
    def _tax_identity_is_complete(self) -> "RestaurantCreate":
        """A restaurant cannot be created without the numbers it will be paid on.

        ⚠️ **ON CREATE ONLY, AND `RestaurantUpdate` IS DELIBERATELY UNTOUCHED.**
        Every restaurant onboarded before this rule existed has no declaration
        and may have no PAN; enforcing it on update would make that back
        catalogue un-editable — a rep could not fix a phone number without
        first chasing a PAN. New restaurants are held to it; old ones are
        migrated deliberately, not by being locked out of their own record.

        ⚠️ **AND THIS IS WHY THE WIZARD'S CLIENT-SIDE CHECK IS NOT THE RULE.**
        `validateStep` refuses the same things, which is where an operator
        should meet them — but a form is a convenience and this is the
        boundary. The staff restaurant page posts here too.
        """
        if not (self.business_pan or "").strip():
            raise ValueError(
                "A business PAN is required. It is what the settlement account "
                "is registered against, and a restaurant cannot be paid without one."
            )

        if self.turnover_above_threshold is None:
            raise ValueError(
                "Say whether annual turnover is above the GST registration "
                "threshold. It decides whether a GSTIN is required."
            )

        if self.turnover_above_threshold and not (self.gstin or "").strip():
            raise ValueError(
                "Turnover above the GST threshold requires a GSTIN. A "
                "restaurant registered for GST must invoice under it."
            )

        # ⚠️ **THE OWNER'S NUMBER, BECAUSE IT IS THE ONLY DOOR THEY HAVE
        # (README §208).** Restaurant owners sign in with a code sent to
        # `restaurants.owner_phone` over WhatsApp — `app/identity/whatsapp.py`
        # is the whole of it, and there is no second method: "NOKVO Dine's Meta
        # app carries Facebook Login for Business, whose configurations may only
        # request business permissions, so there is no identity-only Facebook
        # sign-in to build."
        #
        # So a restaurant created without one is a restaurant whose owner can
        # never reach their own console, and nothing downstream reports it —
        # `ConnectOut.owner.can_sign_in` describes the Facebook identity the
        # Embedded Signup proved, which is a different fact and reads as
        # reassurance. This field was optional in the wizard and in this schema
        # until §208, so a rep tabbing past it was one keystroke from that.
        #
        # Held to the same boundary as the PAN above and for the same reason:
        # `RestaurantUpdate` is untouched, so the back catalogue of restaurants
        # onboarded before this rule stays editable.
        if not (self.owner_phone or "").strip():
            raise ValueError(
                "The owner's WhatsApp number is required. It is the only way "
                "they can sign in — their code is sent to it — so a restaurant "
                "without one has an owner who can never reach the console."
            )
        return self


class RestaurantUpdate(_RestaurantFields):
    name: str | None = Field(default=None, min_length=1, max_length=120)


class RestaurantDetail(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    slug: str
    name: str
    business_type: str
    cuisine: str | None
    hours: str | None
    delivery_area: str | None
    delivery_fee_paise: int
    min_order_paise: int
    tax_rate: float
    #: Where the tax comes from, not whether there is any. See `_RestaurantFields`.
    prices_include_gst: bool
    prep_time_minutes: int
    acceptance_sla_minutes: int
    opens_at: time | None
    closes_at: time | None
    timezone: str
    voice_language: str | None
    bank_ifsc: str | None
    bank_account_holder: str | None
    #: ⚠️ NOT `bank_account_number`. A full account number has no reason to
    #: leave the database — the console shows who it belongs to and which
    #: branch, which is enough to recognise the right account.
    cashfree_vendor_id: str | None
    accepts_orders: bool
    max_concurrent_orders: int
    latitude: float | None
    longitude: float | None
    delivery_radius_km: float | None
    gstin: str | None
    business_pan: str | None
    legal_name: str | None
    registered_address: str | None
    cover_image_url: str | None
    gallery_image_urls: list[str]
    self_delivery: bool
    self_delivery_per_km_paise: int | None
    flat_delivery_fee: bool
    #: Whether this kitchen covers NOKVO's per-order fee instead of its diners.
    #:
    #: ⚠️ READ-ONLY ON THIS SURFACE. The owner sets it from their own console
    #: at `PATCH /api/pricing`; staff see it here because "why is this
    #: restaurant's share a platform fee light" is a support question, and the
    #: answer is this field. Staff changing a restaurant's commercial terms for
    #: them is a different decision and deliberately not one this form makes.
    fee_borne_by_restaurant: bool
    whatsapp_phone: str | None
    owner_phone: str | None
    support_name: str | None
    support_email: str | None
    tags: list[str]
    is_demo: bool
    created_at: datetime


class RestaurantRow(BaseModel):
    """One line of the staff list.

    LEAN ON PURPOSE. Every field here is a field that leaks if this surface is
    ever compromised, and a staff list is for finding a restaurant and seeing
    whether its WhatsApp works — not for reading its business. No order counts,
    no revenue, no diner data, no owner identity, and nothing from
    `last_provider_state` (raw Graph payloads carry third-party business names).

    The WhatsApp half is a `ConnectionOut`, the same serializer the merchant
    console uses. One connection serializer in the codebase, not two — a second
    is a second place to forget that a credential must not be in it.
    """

    id: int
    slug: str
    name: str
    cuisine: str | None
    whatsapp_phone: str | None
    accepts_orders: bool
    is_demo: bool
    created_at: datetime
    whatsapp: ConnectionOut | None = None


# ------------------------------------------------------------ embedded signup


class SignupConfig(BaseModel):
    """What the console needs to open Meta's popup.

    Served rather than baked into the frontend build: the test app and the
    production app are different ids, and a rebuild is a worse way to switch
    between them than a deploy.
    """

    app_id: str
    config_id: str
    graph_version: str
    # False when either id is unset. The console shows why instead of opening a
    # popup that cannot return a code.
    ready: bool


def required_document_kinds(business_type: str) -> tuple[DocumentKind, ...]:
    """Documents the onboarding gate needs before spending Meta's code."""

    if business_type == BUSINESS_TYPE_SOLE_PROPRIETOR:
        return (DocumentKind.business_pan,)
    return (DocumentKind.incorporation, DocumentKind.business_pan)


class RestaurantCreateIn(BaseModel):
    """Everything about a restaurant EXCEPT its WhatsApp connection.

    ⚠️ ONBOARDING IS TWO CALLS NOW, AND THE SPLIT IS THE §124 DECISION. It used
    to be one — a single `OnboardIn`, retired with the route that took it — because
    a restaurant with no WABA cannot take an order and there was no useful state
    between "nothing" and "connected". Making payment a hard gate BEFORE the
    Meta popup created exactly such a state: a restaurant that exists, is shut,
    has a plan, and is waiting for its owner to pay.

    The cost is stated rather than hidden. An abandoned wizard now leaves a row
    holding a unique, frozen slug — which is precisely what deleting the old
    plain-create route was meant to prevent. `OnboardingReconciler` reaps them.
    """

    restaurant: RestaurantCreate

    #: Which plan the owner chose. One of `app/models/plan.py:PLANS`.
    #:
    #: ⚠️ REQUIRED, AND NOW LOAD-BEARING RATHER THAN ADMINISTRATIVE. It used to
    #: record what price was agreed; since §124 it decides what is charged
    #: minutes later, on the same screen.
    plan_code: str | None = Field(default=None, min_length=1, max_length=32)

    #: What the rep agreed this restaurant pays each month, in paise.
    #:
    #: ⚠️ **OPTIONAL HERE AND COMPULSORY IN THE WIZARD, WHICH IS THE PATTERN
    #: THIS ENDPOINT ALREADY USES FOR MONEY.** `app/api/admin.py` argues it for
    #: the per-kilometre rate: a 422 would start failing a caller that
    #: legitimately has no opinion about a price, while "choose deliberately"
    #: belongs "in front of the person choosing". Omitted means the list price,
    #: which is what every restaurant signed up for before a rep could agree
    #: anything else.
    #:
    #: ⚠️ **THE RANGE, THOUGH, IS REFUSED HERE AND NOT ONLY IN THE BROWSER.**
    #: This number is registered on a mandate the bank honours for the whole
    #: term; a typo that reached it would debit the wrong sum every month until
    #: somebody re-registered. A field validator is the cheapest place for that
    #: to be impossible.
    monthly_paise: int | None = Field(default=None)

    @field_validator("monthly_paise")
    @classmethod
    def _within_bounds(cls, value: int | None) -> int | None:
        if value is None:
            return None
        if not monthly_within_bounds(value):
            raise ValueError(
                f"the monthly price must be between "
                f"{MIN_MONTHLY_PAISE // 100} and {MONTHLY_PAISE // 100} rupees"
            )
        return value

    #: Start a free trial — which runs to `trial.TRIAL_ENDS_AT`, a fixed date
    #: shared by every trial, NOT a per-restaurant window — instead of
    #: collecting a first payment.
    #:
    #: ⚠️ **AND A TRIAL IS SOLD WITHOUT A PLAN OR A PRICE SINCE §215.** This
    #: field used to insist on `plan_code` precisely because it was "the only
    #: record of what was agreed in the room" — an argument §214 showed was
    #: already hollow: `start_trial` overwrites `plan_code` with the trial plan
    #: seconds later, and nothing ever puts it back, so the field recorded
    #: nothing. A plan a rep could not honour, collected to be destroyed.
    #:
    #: Nothing is agreed on a trial now. The plan and the price are chosen when
    #: somebody actually converts, through
    #: `POST /subscription/checkout`, which is the first moment either number
    #: means anything.
    free_trial: bool = False

    @model_validator(mode="after")
    def _a_trial_is_sold_without_a_plan(self) -> "RestaurantCreateIn":
        """A plan and a price belong to a sale, and a trial is not one yet.

        ⚠️ **ABSENT RATHER THAN IGNORED, AND THE DIFFERENCE IS THE WHOLE RULE.**
        Accepting a `plan_code` on a trial and quietly dropping it is how the
        old behaviour looked correct for a year: a rep agreed 12 months, the
        field carried it, and `start_trial` threw it away. A 422 is what makes
        "no plan is chosen here" true rather than merely documented.

        ⚠️ AND A NON-TRIAL STILL CANNOT BE CREATED WITHOUT ONE. `plan_code`
        became optional on the model for the trial's sake only; it is required
        on every other path, which is where the mandate's amount and cycle come
        from.
        """
        if self.free_trial:
            if self.plan_code is not None:
                raise ValueError(
                    "a free trial is started without a plan — the plan and the "
                    "price are agreed when it converts, not now"
                )
            if self.monthly_paise is not None:
                raise ValueError(
                    "a free trial is started without a price — nothing is "
                    "charged, so there is nothing to agree yet"
                )
            return self

        if not (self.plan_code or "").strip():
            raise ValueError(
                "plan_code is required: it decides what the mandate charges "
                "and for how many months"
            )
        return self

    #: Determines which business documents are required. A sole proprietor is
    #: not incorporated, so requiring a certificate of incorporation there makes
    #: the form ask for a document that may not exist.
    business_type: str = Field(default=BUSINESS_TYPE_COMPANY)

    @field_validator("business_type")
    @classmethod
    def _known_business_type(cls, value: str) -> str:
        if value not in BUSINESS_TYPES:
            raise ValueError("business_type must be company or sole_proprietor")
        return value

    #: Handles from `POST /api/admin/documents/stage`, one per document.
    documents: list[str] = Field(default_factory=list, max_length=8)


class TermsLinkOut(BaseModel):
    """A fresh acceptance link for a restaurant that already exists (§208).

    ⚠️ **THE PLAINTEXT EXISTS FOR ONE RESPONSE AND IS NOT STORED.**
    `TermsAcceptance.token_hash` holds a fingerprint, which is what makes a
    stolen database useless for opening somebody's agreement — so this is the
    only moment the link can be read, exactly as it was at creation. A rep who
    closes the tab needs this route again, not a lookup.
    """

    terms_url: str
    #: When it stops working. 24 hours, `terms.LINK_TTL` — long enough for "my
    #: phone is in the car", short enough to happen in the sitting somebody can
    #: explain the document in.
    expires_at: datetime


class RestaurantCreatedOut(BaseModel):
    """What the wizard needs to move on to payment."""

    restaurant: RestaurantDetail
    settlement_warning: str | None = None

    #: The link the OWNER opens on their OWN phone to accept the terms.
    #:
    #: ⚠️ THE REP READS THIS OUT OR SHOWS THE QR; THEY DO NOT CLICK IT. The
    #: whole design of `app/api/terms.py` is that the counterparty agrees, not
    #: that NOKVO's employee asserts they did.
    terms_url: str | None = None
    plan_code: str
    #: What the first payment will be, so the pay step can show it without
    #: mirroring the price table a second time.
    monthly_paise: int
    term_months: int


class ConnectIn(BaseModel):
    """Meta's half, against a restaurant that already exists and has paid."""

    # Meta's authorization code from the popup. Single-use and short-lived:
    # never logged, never put in a query string, never persisted.
    code: str = Field(min_length=1, max_length=1024)

    # HINTS, NOT INPUTS. The popup hands the browser these alongside the code
    # and they are only ever cross-checked against what the token itself
    # grants — see `MetaOnboardingProvider.resolve_waba`. Trusting them would
    # let a rep's machine claim a WABA the owner never consented to share.
    waba_id: str | None = Field(default=None, max_length=64)
    phone_number_id: str | None = Field(default=None, max_length=64)


class ConnectOut(BaseModel):
    restaurant: RestaurantDetail
    whatsapp: ConnectionOut
    owner: OwnerAccountOut

    # ⚠️ NO `terms_url` HERE, AND IT CANNOT BE ADDED. The token is stored only
    # as a hash (`terms_acceptances.token_hash`), so the plaintext exists for
    # exactly one moment — the response to `POST /restaurants`. The wizard
    # carries it forward from there. Re-minting on this route would silently
    # invalidate the link the rep had already read out to the owner.


class OwnerAccountOut(BaseModel):
    """What became of the owner's console account, for the rep's screen.

    REPORTED RATHER THAN RAISED. Every refusal in `identity/owner.py` leaves a
    restaurant that is connected and can take orders — only its owner cannot
    sign in yet. Failing the whole onboarding over that would throw away a
    working WhatsApp connection and a spent, single-use signup code, so the
    rep is told instead and the restaurant stands.

    `name` is the console name to read out to the owner. `can_sign_in` is the
    one thing the screen actually branches on, so it is computed here rather
    than by comparing outcome strings in TypeScript.
    """

    outcome: str
    can_sign_in: bool
    name: str | None = None
